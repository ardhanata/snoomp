#!/usr/bin/env python3
"""
Require a running Snoomp to complete one real check, from the API through the worker and back.

    SMOKE_PASSWORD=... python scripts/smoke-test.py --url http://localhost:8008 --target api:8000

--target is an HTTP address as the worker sees it. A temporary monitor is created and removed.
In CI it also restores the first database backup and requires the monitors in it to come back.
Uses the standard library only.
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


class Api:
    def __init__(self, url: str) -> None:
        self.url, self.token = url.rstrip("/"), None

    def call(self, method: str, path: str, data=None, form: bool = False):
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        body = None
        if data is not None:
            body = (urllib.parse.urlencode(data) if form else json.dumps(data)).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
        request = urllib.request.Request(self.url + path, body, headers, method=method)
        with urllib.request.urlopen(request, timeout=15) as response:
            content = response.read()
        return json.loads(content) if content and response.headers.get_content_type() == "application/json" else content


def wait(what: str, seconds: int, attempt):
    """First truthy result of `attempt`, retried until the time is up."""
    deadline, last = time.monotonic() + seconds, None
    while time.monotonic() < deadline:
        try:
            result = attempt()
            if result:
                print(f"ok    {what}", flush=True)
                return result
        except (urllib.error.URLError, ConnectionError, TimeoutError) as exc:
            last = exc
        time.sleep(2)
    sys.exit(f"FAIL  {what}: nothing after {seconds}s{f' ({last})' if last else ''}")


def check_restore(api: Api, sign_in) -> None:
    """Back up, lose a monitor, restore, and find it again. Only for CI: it replaces the database."""
    monitor = api.call("POST", "/api/targets", {
        "name": "In the backup", "type": "ssh", "host": "127.0.0.1", "check_interval": 3600, "enabled": False,
        "config_json": {"username": "u", "password": "smoke-credential"}})
    run = lambda *command: subprocess.run(command, check=True)  # noqa: E731
    run("docker", "compose", "exec", "-T", "backup", "sh", "/db-backup.sh", "once")
    if not api.call("GET", "/api/backup/status")["ok"]:
        sys.exit("FAIL  Snoomp does not see the backup")
    dump = subprocess.run(
        ("docker", "compose", "exec", "-T", "db", "sh", "-c", 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"'),
        check=True, capture_output=True).stdout
    if b"smoke-credential" in dump or b"enc:1:" not in dump:
        sys.exit("FAIL  the credential is not encrypted in the database")
    api.call("DELETE", f"/api/targets/{monitor['id']}")
    # The files belong to root.
    run("sudo", "sh", "-c", "bash scripts/restore.sh \"$(ls data/backups/snoomp-*.dump | tail -n 1)\"")
    api.token = wait("sign in after the restore", 120, sign_in)["access_token"]
    if monitor["id"] not in [t["id"] for t in api.call("GET", "/api/targets")]:
        sys.exit("FAIL  the monitor in the backup did not come back")
    run("docker", "compose", "exec", "-T", "api", "python", "-m", "app.vault", "status")
    print("ok    the backup restores, and its credentials open", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", required=True)
    parser.add_argument("--target", required=True, metavar="HOST:PORT")
    parser.add_argument("--username", default="admin")
    args = parser.parse_args()
    password = os.environ.get("SMOKE_PASSWORD")
    if not password:
        sys.exit("Set SMOKE_PASSWORD to the password of the account.")
    host, port = args.target.rsplit(":", 1)

    api = Api(args.url)
    wait("API answers", 120, lambda: api.call("GET", "/api/version"))
    wait("web page is served", 10, lambda: b"<div id=\"root\"" in api.call("GET", "/"))

    def sign_in():
        return api.call("POST", "/api/auth/login", {"username": args.username, "password": password}, form=True)

    api.token = wait("sign in", 20, sign_in)["access_token"]

    monitor = api.call("POST", "/api/targets", {
        "name": "Smoke test", "type": "http", "host": host, "port": int(port), "path": "/api/version",
        "check_interval": 10, "config_json": {"scheme": "http"}})
    try:
        beats = wait("worker records a check", 90, lambda: api.call(
            "GET", f"/api/dashboard/targets/{monitor['id']}/heartbeats"))
        if beats[-1]["status"] != "up":
            sys.exit(f"FAIL  the check is '{beats[-1]['status']}': {beats[-1]['error']}")
        print("ok    the check is up", flush=True)
        wait("health reports ok", 10, lambda: api.call("GET", "/api/health")["status"] == "ok")
    finally:
        api.call("DELETE", f"/api/targets/{monitor['id']}")
    if os.environ.get("CI") == "true":
        check_restore(api, sign_in)
    print("Snoomp works end to end.")


if __name__ == "__main__":
    main()
