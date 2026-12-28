import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.checkers import winrm
from app.models.credential import DEFAULT_PORTS, LOGIN_FIELDS, Credential
from app.redaction import REDACTED, reuses_secret_on_new_endpoint
from app.routes.credentials import CredentialIn
from app.routes.targets import TargetCreateUpdate, _validate_config
from app.services import findings, thresholds


def _sample_payload(**overrides):
    data = {
        "cpu_idle_percent": 72.5,
        "cpu_load_percent": 99.0,  # Must be ignored when cpu_idle_percent is present.
        "mem_total_kb": 16 * 1024 * 1024,
        "mem_free_kb": 4 * 1024 * 1024,
        "uptime_seconds": 2 * 86400 + 3 * 3600 + 15 * 60,
        "hostname": "WIN-APP01",
        "os_name": "Microsoft Windows Server 2022 Standard",
        "cpu_cores": 8,
        "disks": [
            {"device_id": "C:", "volume_name": "OS", "size": 100 * 1024**3, "free_space": 40 * 1024**3},
            {"device_id": "D:", "volume_name": "Data", "size": 200 * 1024**3, "free_space": 60 * 1024**3},
        ],
        "services": [
            {"name": "Spooler", "display_name": "Print Spooler", "status": "Running", "start_mode": "Auto"},
            {"name": "W3SVC", "display_name": "World Wide Web", "status": "Running", "start_mode": "Auto"},
        ],
    }
    data.update(overrides)
    return json.dumps(data)


def test_winrm_cpu_uses_idle_and_parses_metrics():
    mock_client = MagicMock()
    mock_client.execute_ps.return_value = (_sample_payload(), MagicMock(), False)

    with patch("pypsrp.client.Client", return_value=mock_client) as ctor:
        res = asyncio.run(
            winrm.check_winrm(
                host="10.0.0.10",
                username="svc_monitor",
                password="SecretValue!1",
                port=5986,
                auth_method="ntlm",
                use_ssl=True,
                ignore_tls=False,
                services=["Spooler", "W3SVC"],
                timeout=30,  # Must be clamped to <= 4s connect timeout.
            )
        )

    assert res.status == "up"
    assert res.error is None
    assert res.details["cpu_percent"] == 27.5
    assert res.details["mem_percent"] == 75.0
    assert res.details["ram_total_gb"] == 16.0
    assert res.details["disk_percent"] == 70.0  # Fullest fixed drive (D: 140/200)
    assert res.details["disk_total_gb"] == 300.0
    assert res.details["cpu_cores"] == 8
    assert res.details["uptime"] == "2d 3h 15m"
    assert res.details["hostname"] == "WIN-APP01"
    assert res.details["services_down"] == []
    assert len(res.details["disks"]) == 2
    assert ctor.call_args.kwargs["connection_timeout"] == 4
    assert ctor.call_args.kwargs["cert_validation"] is True
    assert ctor.call_args.kwargs["ssl"] is True
    assert ctor.call_args.kwargs["auth"] == "ntlm"


def test_winrm_cpu_falls_back_to_load_only_when_idle_missing():
    parsed = winrm._parse_metrics_payload(_sample_payload(cpu_idle_percent=None, cpu_load_percent=42.3), [])
    assert parsed["cpu_percent"] == 42.3


def test_winrm_stopped_service_is_critical_and_survives_thresholds():
    payload = _sample_payload(
        services=[
            {"name": "Spooler", "display_name": "Print Spooler", "status": "Stopped", "start_mode": "Auto"},
        ]
    )
    mock_client = MagicMock()
    mock_client.execute_ps.return_value = (payload, MagicMock(), False)

    with patch("pypsrp.client.Client", return_value=mock_client):
        res = asyncio.run(
            winrm.check_winrm(
                host="10.0.0.10",
                username="svc_monitor",
                password="pw",
                services=["Spooler", "MissingSvc"],
            )
        )

    assert res.status == "critical"
    assert "Spooler" in res.error
    assert "MissingSvc" in res.error
    assert res.details["services_down"] == ["Spooler", "MissingSvc"]

    target = SimpleNamespace(type="winrm", config_json={})
    status, breach = thresholds.apply(target, res.status, 10.0, res.details, global_thresholds={})
    assert status == "critical"
    assert breach is not None
    assert "Windows service not running:" in breach
    assert "Spooler" in breach
    assert "MissingSvc" in breach

    # Even when CPU/RAM/Disk are below limits and checker passed "up", thresholds.apply catches services_down.
    status2, breach2 = thresholds.apply(target, "up", 10.0, res.details, global_thresholds={})
    assert status2 == "critical"
    assert "Windows service not running:" in breach2


@pytest.mark.parametrize(
    "bad_service",
    [
        "Spooler; calc.exe",
        "$(whoami)",
        "svc'name",
        "svc`id",
        "a" * 129,
        "svc\nname",
    ],
)
def test_winrm_rejects_service_name_injection(bad_service):
    with pytest.raises(ValueError):
        winrm.validate_service_names([bad_service])


def test_winrm_rejects_too_many_services():
    with pytest.raises(ValueError):
        winrm.validate_service_names([f"Svc{i}" for i in range(winrm.MAX_SERVICES + 1)])


def test_winrm_rejects_oversized_output():
    huge = '{"x":"' + ("a" * (winrm.MAX_OUTPUT_BYTES + 10)) + '"}'
    with pytest.raises(ValueError, match="maximum allowed size"):
        winrm._parse_metrics_payload(huge, [])


def test_winrm_rejects_bad_auth_and_scrubs_password_from_errors():
    res_bad_auth = asyncio.run(
        winrm.check_winrm(host="10.0.0.10", username="u", password="p", auth_method="kerberos-invalid")
    )
    assert res_bad_auth.status == "down"
    assert "Unsupported WinRM auth method" in res_bad_auth.error

    secret = "SuperSecretWinRMPass!99"
    mock_client = MagicMock()
    mock_client.execute_ps.side_effect = RuntimeError(f"auth failed for password={secret} raw {secret}")
    with patch("pypsrp.client.Client", return_value=mock_client):
        res = asyncio.run(winrm.check_winrm(host="10.0.0.10", username="u", password=secret))
    assert res.status == "down"
    assert secret not in res.error


def test_winrm_tls_and_auth_downgrade_blocked_when_reusing_password():
    old_target = SimpleNamespace(
        type="winrm",
        host="10.0.0.10",
        port=5986,
        path=None,
        config_json={"username": "admin", "password": "secret", "use_ssl": True, "ignore_tls": False, "auth_method": "ntlm"},
    )
    assert reuses_secret_on_new_endpoint(
        old_target, "winrm", "10.0.0.10", 5986,
        {"username": "admin", "password": REDACTED, "use_ssl": True, "ignore_tls": False, "auth_method": "ntlm"},
    ) is False
    assert reuses_secret_on_new_endpoint(
        old_target, "winrm", "10.0.0.10", 5986,
        {"username": "admin", "password": REDACTED, "use_ssl": True, "ignore_tls": True, "auth_method": "ntlm"},
    ) is True
    assert reuses_secret_on_new_endpoint(
        old_target, "winrm", "10.0.0.10", 5986,
        {"username": "admin", "password": REDACTED, "use_ssl": False, "ignore_tls": False, "auth_method": "ntlm"},
    ) is True
    assert reuses_secret_on_new_endpoint(
        old_target, "winrm", "10.0.0.10", 5986,
        {"username": "admin", "password": REDACTED, "use_ssl": True, "ignore_tls": False, "auth_method": "basic"},
    ) is True


def test_winrm_credential_and_target_validation():
    assert LOGIN_FIELDS["winrm"] == ("username", "password")
    assert DEFAULT_PORTS["winrm"] == 5986

    cred_in = CredentialIn(name="win-prod", kind="winrm", username="svc", password="pw", allowed_hosts=["10.0.0.0/24"])
    assert cred_in.kind == "winrm"

    cred = Credential(id="c1", name="win-prod", kind="winrm", allowed_hosts=["10.0.0.0/24"])
    assert cred.permits("10.0.0.5", 5986) is True
    assert cred.permits("10.0.0.5", 5985) is False
    assert cred.permits("192.168.1.5", 5986) is False

    t = TargetCreateUpdate(
        name="Win01",
        type="winrm",
        host="10.0.0.10",
        config_json={"auth_method": "ntlm", "use_ssl": True, "ignore_tls": False, "services": ["Spooler"]},
    )
    _validate_config(t.config_json, t.type)

    with pytest.raises(Exception):
        _validate_config({"services": ["Spooler; rm -rf /"]}, "winrm")

    reading = findings.read_error("Windows service not running: W3SVC", SimpleNamespace(type="winrm", port=5986))
    assert reading.cause == "Application"
    assert "W3SVC" in reading.text


def test_winrm_surfaces_sanitized_streams_error():
    secret = "TopSecretPW!123"
    streams = SimpleNamespace(error=[f"Access denied while querying WMI with {secret}"])
    mock_client = MagicMock()
    mock_client.execute_ps.return_value = ("", streams, True)

    with patch("pypsrp.client.Client", return_value=mock_client):
        res = asyncio.run(winrm.check_winrm(host="10.0.0.10", username="snoomp", password=secret))

    assert res.status == "down"
    assert "Access denied while querying WMI" in res.error
    assert secret not in res.error
    assert res.error != "WinRM command failed"


def test_winrm_all_null_metrics_with_errors_reports_down():
    payload = json.dumps({
        "cpu_idle_percent": None,
        "cpu_load_percent": None,
        "mem_total_kb": None,
        "mem_free_kb": None,
        "disks": [],
        "services": [],
        "errors": ["Access is denied"],
    })
    mock_client = MagicMock()
    mock_client.execute_ps.return_value = (payload, SimpleNamespace(error=[]), False)

    with patch("pypsrp.client.Client", return_value=mock_client):
        res = asyncio.run(winrm.check_winrm(host="10.0.0.10", username="snoomp", password="pw"))

    assert res.status == "down"
    assert "Access is denied" in res.error
