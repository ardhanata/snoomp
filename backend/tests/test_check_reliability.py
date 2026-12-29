"""Faults that gave a monitor a wrong status, no status, or an alert too many."""
import asyncio
import datetime
import os
import stat
import subprocess
import threading
from types import SimpleNamespace

import apprise
import httpx
import pytest
import redis
from apscheduler.schedulers.background import BackgroundScheduler
from pymongo.errors import OperationFailure
from sqlalchemy.orm import sessionmaker

import worker.tasks as tasks
from app.checkers import mongodb, ping, ssh
from app.checkers.base import CheckerResult, evaluate_resource_status
from app.checkers.http import check_http
from app.checkers.redis_check import check_redis
from app.checkers.winrm import _build_collection_script, _parse_metrics_payload, validate_service_names
from app.models.heartbeat import Heartbeat
from app.models.incident import Incident
from app.models.target import Target
from app.models import registry  # noqa: F401 — db_engine creates the tables that are loaded
from app.scheduler import runner
from app.services import incidents
from app.services.notification_service import build_apprise_uri, dispatch_notification
from tests.test_push_monitors import _check, _latest, _target, db  # noqa: F401 — fixture


# -- one problem, one alert ------------------------------------------------------------------
def test_two_checks_at_once_open_one_incident(db_engine):
    """A slow check and "Check now" can end together. Both saw no open incident and both sent an alert."""
    session = sessionmaker(bind=db_engine)
    with session() as setup:
        setup.add(Target(id="race", name="race", type="tcp", host="h", tags=[], config_json={}))
        setup.commit()
    both_recorded, alerts = threading.Barrier(2, timeout=10), []

    def check():
        with session() as own:
            target = own.get(Target, "race")
            own.add(Heartbeat(target_id="race", status="down"))
            own.flush()
            both_recorded.wait()
            change = incidents.record_transition(own, target, "down", 0)
            own.commit()
            if change:
                alerts.append(change)

    try:
        threads = [threading.Thread(target=check) for _ in range(2)]
        [t.start() for t in threads]
        [t.join(timeout=20) for t in threads]
        with session() as after:
            assert after.query(Incident).filter_by(target_id="race").count() == 1
        assert len(alerts) == 1
    finally:
        with session() as clean:
            for model in (Incident, Heartbeat):
                clean.query(model).filter_by(target_id="race").delete()
            clean.query(Target).filter_by(id="race").delete()
            clean.commit()


# -- every check leaves a result -------------------------------------------------------------
def test_a_check_that_breaks_is_recorded(db, monkeypatch):  # noqa: F811
    """Without a heartbeat the monitor kept its last status, so it stayed green for ever."""
    target = _target(db)
    target.type = "http"
    db.commit()

    async def broken(*_args, **_kwargs):
        raise TypeError("argument of type 'int' is not iterable")

    monkeypatch.setattr(tasks, "check_http", broken)
    _check(db, target)
    beat = _latest(db, target)
    assert beat.status == "warning" and "could not run" in beat.error


@pytest.mark.parametrize("interval,limit", [(10, 120), (300, 300)])
def test_old_checks_leave_the_queue(monkeypatch, interval, limit):
    """After a stop of the worker, hours of queued checks ran one after another before the new ones."""
    sent = {}
    monkeypatch.setattr(tasks.run_check_task, "apply_async", lambda args, **options: sent.update(args=args, **options))
    monkeypatch.setattr(tasks.run_check_task, "delay", lambda *args: sent.update(args=args))
    runner._make_job("t", interval)
    assert list(sent["args"]) == ["t"] and sent["expires"] == limit


@pytest.mark.parametrize("kind", ["http", "winrm"])
def test_a_new_monitor_is_checked_at_once(kind):
    """The first check came after one whole interval, up to a day, and the monitor showed "down" until then."""
    scheduler = BackgroundScheduler()
    scheduler.start(paused=True)
    try:
        runner.add_target_job(scheduler, Target(id="new", name="new", type=kind, check_interval=86400))
        wait = scheduler.get_job("check_new").next_run_time - datetime.datetime.now(datetime.timezone.utc)
        assert wait < datetime.timedelta(seconds=10)
    finally:
        scheduler.shutdown(wait=False)


# -- response time ---------------------------------------------------------------------------
def test_ping_command_reports_the_round_trip(monkeypatch):
    """Three pings take two seconds, which is over the default latency limit of one second."""
    answer = "rtt min/avg/max/mdev = 0.310/0.420/0.510/0.050 ms"
    times = iter([100.0, 102.05])
    monkeypatch.setattr(ping.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(ping.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=answer, stderr=""))
    result = ping._ping_subprocess("host.example")
    assert result.status == "up" and result.response_time_ms == 0.42


def test_windows_that_refuses_ping_is_not_slow(monkeypatch):
    """The Windows firewall blocks ping by default; then the PowerShell run counted as latency."""
    async def windows(**_kwargs):
        return CheckerResult("up", 4200.0, details={})

    monkeypatch.setattr(tasks, "check_winrm", windows)
    monkeypatch.setattr(tasks, "check_icmp", lambda **_: CheckerResult("down", 0.0, "Host unreachable"))
    monkeypatch.setattr(tasks, "check_tcp", lambda host, port, timeout: CheckerResult("up", 1.7, details={"port": port}))
    target = Target(id="w", name="w", type="winrm", host="h", config_json={})
    assert asyncio.run(tasks.execute_checker(target))["response_time_ms"] == 1.7


# -- SSH -------------------------------------------------------------------------------------
def test_an_unreadable_mount_does_not_make_the_host_down(tmp_path, monkeypatch):
    """`df` ends with code 1 when it may not read one mount, and prints all others."""
    programs = {
        "uptime": "echo 'up 3 days'",
        "free": "echo 'Mem: 16000 4000 8000 0 4000 12000'",
        "df": "echo '/dev/sda1 100G 40G 60G 40% /'; echo 'df: /run/user/1000/doc: Operation not permitted' >&2; exit 1",
        "nproc": "echo 4",
    }
    for name, body in programs.items():
        path = tmp_path / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    run = subprocess.run(["sh", "-c", ssh.LINUX_COMMAND], capture_output=True, text=True,
                         env={"PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert run.returncode == 0
    metrics = ssh.parse_metrics_output(run.stdout)
    assert metrics["disk_percent"] == 40.0 and metrics["mem_percent"] == 25.0 and metrics["cpu_cores"] == 4


def test_a_figure_that_ssh_did_not_read_is_not_zero():
    """Without an answer from df the disk showed 0% used, which is never above a limit."""
    linux = ssh.parse_metrics_output("up 1 day\n0.10 0.10 0.10 1/1 1\n4")
    windows = ssh.parse_windows_metrics_output("CPU_PCT=5")
    for figures in (linux, windows):
        assert [figures[k] for k in ("mem_percent", "disk_percent", "ram_total_gb", "disk_total_gb")] == [None] * 4
        assert evaluate_resource_status(5.0, figures["mem_percent"], figures["disk_percent"]) == ("up", None)


def test_a_full_disk_does_not_hide_beside_a_large_empty_one():
    """The total of all disks was 10% here, so nobody heard that the root disk was full."""
    linux = ssh.parse_metrics_output("up 1 day\n/dev/a 20G 20G 0 100% /\n/dev/b 980G 80G 900G 9% /data\n0.1 0.1 0.1 1/1 1\n4")
    windows = ssh.parse_windows_metrics_output("DISK=C:~~100~97\nDISK=D:~Data~900~5")
    assert (linux["disk_percent"], linux["disk_total_gb"]) == (100.0, 1000.0)
    assert (windows["disk_percent"], windows["disk_total_gb"]) == (97.0, 1000.0)


def test_the_fullest_disk_is_found_after_the_last_one_in_the_list():
    many = "\n".join(f"overlay 100G 40G 60G 40% /c/{i}" for i in range(ssh.MAX_DISKS))
    assert ssh.parse_metrics_output(f"{many}\n/dev/b 10G 9G 1G 99% /late\n4")["disk_percent"] == 99.0


@pytest.mark.parametrize("row", [
    "/dev/loop3 64M 64M 0 100% /snap/core20/1", "/dev/loop9 64M 64M 0 100% /var/lib/snapd/snap/core20/1",
    "/dev/sr0 4.4G 4.4G 0 100% /media/cdrom", "composefs 14M 14M 0 100% /",
    "efivarfs 256K 250K 6K 98% /sys/firmware/efi/efivars", "tmpfs 1M 1M 0 100% /run/x"])
def test_a_volume_that_is_always_full_is_not_a_full_disk(row):
    """A snap, a CD or another read-only image has no free space by design."""
    assert ssh.parse_metrics_output(f"{row}\n/dev/a 100G 40G 60G 40% /home\n4")["disk_percent"] == 40.0


def test_windows_over_ssh_reads_only_fixed_drives():
    """A CD has no free space, and a drive without that value would count as full."""
    assert "$_.DriveType -eq 3" in ssh.WINDOWS_COMMAND and "$_.FreeSpace -ne $null" in ssh.WINDOWS_COMMAND


def test_cpu_of_a_host_that_is_checked_every_ten_minutes(monkeypatch):
    """The last sample was kept for three minutes, so the load average was shown as CPU use."""
    samples = iter([("cpu  1000 50 200 8000 100 10 20 0", 1_000_000.0), ("cpu  1100 50 250 8600 100 10 20 0", 1_000_600.0)])
    monkeypatch.setenv("REDIS_URL", "")
    ssh._memory_cpustat_cache.clear()

    async def linux(**kwargs):
        counters, now = next(samples)
        monkeypatch.setattr(ssh.time, "time", lambda: now)
        return CheckerResult("up", 1.0, details=ssh.parse_metrics_output(
            f"up 3 days\n{counters}\n3.20 2.10 1.50 2/500 1\n4", target_id=kwargs["target_id"],
            sample_ttl=kwargs.get("sample_ttl", 180)))

    monkeypatch.setattr(tasks, "check_ssh", linux)
    monkeypatch.setattr(tasks, "_attach_icmp_ping_latency", lambda *_: None)
    target = Target(id="slow", name="slow", type="ssh", host="h", check_interval=600, config_json={})
    cpu = [asyncio.run(tasks.execute_checker(target))["details"]["cpu_percent"] for _ in range(2)]
    assert cpu == [80.0, 20.0]  # the first check has only the load average


# -- Windows ---------------------------------------------------------------------------------
def test_named_sql_server_instance_can_be_monitored():
    assert validate_service_names(["MSSQL$PROD"]) == ["MSSQL$PROD"]
    # In single quotes PowerShell does not read $PROD as a variable.
    assert "$wanted = @('MSSQL$PROD')" in _build_collection_script(["MSSQL$PROD"])


@pytest.mark.parametrize("name", ["a'b", "a\u2019b", 'a"b', "a`b", "a;b", "a\nb", "$(b)"])
def test_service_names_cannot_leave_the_quotes(name):
    with pytest.raises(ValueError):
        validate_service_names([name])


def test_a_drive_without_a_free_space_value_is_not_full():
    found = _parse_metrics_payload(
        '{"disks": [{"device_id": "C:", "size": 1000, "free_space": 600}, {"device_id": "E:", "size": 1000, "free_space": null}]}', [])
    assert found["disk_percent"] == 40.0


# -- delivery --------------------------------------------------------------------------------
@pytest.mark.parametrize("user,password", [
    ("alerts@example.com", "secret"), ("alerts", "p@ss/w#rd:1?"), ("alerts@example.com", "50%+a b&c")])
def test_email_channel_signs_in_with_any_user_and_password(user, password):
    """An email address as the user name left the server name empty, so no email was ever sent."""
    channel = apprise.Apprise.instantiate(build_apprise_uri("smtp", {
        "smtpHost": "mail.example.com", "smtpPort": 587, "smtpUsername": user, "smtpPassword": password,
        "smtpTo": "ops@example.com, noc@example.com", "smtpFrom": "snoomp@example.com"}))
    assert (channel.smtp_host, channel.port, channel.user, channel.password) == ("mail.example.com", 587, user, password)
    assert [address for _, address in channel.targets] == ["ops@example.com", "noc@example.com"]
    assert channel.from_addr[1] == "snoomp@example.com"


def test_email_on_port_465_is_encrypted_from_the_start():
    """With STARTTLS both sides waited for each other and the alert was lost."""
    config = {"smtpHost": "mail.example.com", "smtpPort": 465, "smtpTo": "ops@example.com", "smtpFrom": "s@example.com"}
    channel = apprise.Apprise.instantiate(build_apprise_uri("smtp", config))
    assert channel.secure_mode == "ssl" and channel.port == 465


def test_email_reaches_every_recipient(monkeypatch):
    """The address of the server was split at the comma, so nobody got the alert."""
    sent = []
    monkeypatch.setattr(apprise.Apprise, "notify", lambda self, **_: sent.extend(self) or True)
    assert dispatch_notification("smtp", {
        "smtpHost": "mail.example.com", "smtpTo": "ops@example.com, noc@example.com", "smtpFrom": "snoomp@example.com"}, "t", "b")
    channel, = sent
    assert [address for _, address in channel.targets] == ["ops@example.com", "noc@example.com"]
    assert channel.from_addr[1] == "snoomp@example.com"


def test_an_alert_that_was_refused_is_not_logged_as_delivered(db, monkeypatch, caplog):  # noqa: F811
    from app.models.notification import Notification

    db.add(Notification(name="Mail", type="smtp", config_json={}, is_default=True, active=True))
    target = _target(db)
    monkeypatch.setattr("app.services.notification_service.dispatch_notification", lambda *a, **k: False)
    with caplog.at_level("INFO"):
        tasks.trigger_alerts(target, "up", "down", db=db)
    assert "did not accept the alert" in caplog.text and "Alert delivered" not in caplog.text


# -- databases -------------------------------------------------------------------------------
def test_redis_without_the_right_to_read_statistics_is_not_down(redis_url):
    admin = redis.Redis.from_url(redis_url)
    admin.execute_command("ACL", "SETUSER", "snoomp-ping", "on", ">pw", "+ping")
    try:
        address = redis_url.split("//")[1].split("@")[-1]
        result = check_redis(f"redis://snoomp-ping:pw@{address}")
        assert result.status == "warning" and "may not read the statistics" in result.error
        assert check_redis(f"redis://snoomp-ping:wrong@{address}").status == "down"
    finally:
        admin.execute_command("ACL", "DELUSER", "snoomp-ping")
        admin.close()


@pytest.mark.parametrize("command,code,status", [
    ("serverStatus", 13, "warning"), ("ismaster", 18, "down"), ("serverStatus", 1, "down")])
def test_mongodb_without_the_right_to_read_statistics_is_not_down(monkeypatch, command, code, status):
    def run(name):
        if name == command:
            raise OperationFailure("not authorized on admin", code)
        return {}

    client = SimpleNamespace(admin=SimpleNamespace(command=run), close=lambda: None)
    monkeypatch.setattr(mongodb, "MongoClient", lambda *_a, **_k: client)
    result = mongodb.check_mongodb("mongodb://h")
    assert result.status == status and ("may not read the statistics" in result.error) == (status == "warning")


# -- addresses -------------------------------------------------------------------------------
def test_http_monitor_with_an_ipv6_address(monkeypatch):
    seen = []

    async def send(_self, request, **_kwargs):
        seen.append(str(request.url))
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    asyncio.run(check_http("2001:db8::7", path="/health", port=8080))
    assert seen == ["http://[2001:db8::7]:8080/health"]


# -- totals ----------------------------------------------------------------------------------
def test_slow_websites_are_in_the_totals(db):  # noqa: F811
    """A website that answers after five seconds is "degraded" and was in none of the counts."""
    from app.routes.dashboard import get_stats

    target = _target(db)
    db.add(Heartbeat(target_id=target.id, status="degraded"))
    db.commit()
    found = get_stats(db)
    assert found["active_targets"] == 1 and found["status_summary"]["warning"] == 1
