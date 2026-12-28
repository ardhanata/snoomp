"""
Rules of the project that no single feature test would notice. They were prose for coding agents before.

Each message says what to do. An entry in one of the lists below is a decision, so change a list only on purpose.
"""
import ast
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.auth import security
from app.database import Base
from app.models import incident, registry  # noqa: F401 (registry loads every table)
from app.redaction import TARGET_SECRET_KEYS
from app.services import dashboard, thresholds

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "frontend" / "src"
SOURCES = sorted([*(BACKEND / "app").rglob("*.py"), *(BACKEND / "worker").rglob("*.py")])


def tree_of(path):
    return ast.parse(path.read_text(encoding="utf-8"))


def functions(tree):
    return [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def calls(tree, name):
    """Calls of `name(...)` and `anything.name(...)`."""
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and (getattr(n.func, "attr", None) == name or getattr(n.func, "id", None) == name)]


# -- access ------------------------------------------------------------------------------------
#: Open to everybody. Ask the owner of the project before you add one.
PUBLIC = {
    "/", "/{full_path:path}", "/api/version", "/api/health",
    "/api/auth/login", "/api/auth/forgot-password", "/api/auth/verify-reset-token", "/api/auth/reset-password",
    "/api/dashboard/push/{target_id}",  # has its own token
    "/api/ws",  # has its own ticket
    "/api/status-pages/public", "/api/status-pages/public/{slug}",
    "/dashboard/coresystem", "/dashboard/coresystem/", "/dashboard/coresystem/assets/{name}",
    "/dashboard/coresystem/api/data", "/dashboard/coresystem/api/trend", "/dashboard/coresystem/healthz",
}
#: Every signed-in person, whatever the role: only their own account
OWN_ACCOUNT = {"/api/auth/me", "/api/auth/logout", "/api/auth/ws-ticket"}


def endpoints(routes):
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from endpoints(inner.routes)
        elif hasattr(route, "dependant"):
            yield route


def dependencies(dependant):
    for item in dependant.dependencies:
        yield item.call
        yield from dependencies(item)


def test_every_endpoint_asks_for_a_role():
    from app.main import app

    roles = {security.require_viewer, security.require_editor, security.require_admin}
    found, wrong = set(), []
    for route in endpoints(app.routes):
        found.add(route.path)
        needs = set(dependencies(route.dependant))
        if route.path in PUBLIC or needs & roles:
            continue
        if route.path in OWN_ACCOUNT and security.get_current_user in needs:
            continue
        wrong.append(route.path)
    assert len(found) > 80, "The routes of the app were not found"
    assert not wrong, f"Add require_viewer, require_editor or require_admin: {wrong}"


# -- credentials -------------------------------------------------------------------------------
#: Where credentials become readable: checks, alerts, and the edits that must keep a stored value
READS_SECRETS = {
    "app/models/target.py": 2, "app/routes/backup.py": 1, "app/routes/credentials.py": 1, "app/routes/dashboard.py": 1,
    "app/routes/notifications.py": 2, "app/routes/targets.py": 4, "app/services/notification_service.py": 1,
    "worker/tasks.py": 2,
}


def test_credentials_are_opened_only_in_known_places():
    found = {}
    for path in SOURCES:
        if count := len(calls(tree_of(path), "config_json_raw")):
            found[path.relative_to(BACKEND).as_posix()] = count
    assert found == READS_SECRETS, "config_json_raw() gives readable passwords. Use config_json for an API answer or a log line"


#: Fields of a monitor that a check reads and that may be shown to every viewer
PLAIN_FIELDS = {
    "timeout", "scheme", "method", "accepted_status_codes", "ignore_tls", "count", "dns_server", "resolve_type", "query",
    "username", "host_key", "known_hosts", "require_host_key", "auth_method", "use_ssl", "services",
}


def test_each_field_of_a_check_is_secret_or_plain():
    check = next(f for f in functions(tree_of(BACKEND / "worker" / "tasks.py")) if f.name == "execute_checker")
    read = {c.args[0].value for c in calls(check, "get") if c.func.value.id == "cfg"}
    assert "password" in read
    unknown = read - TARGET_SECRET_KEYS - PLAIN_FIELDS - {"headers"}  # each header is a secret of its own
    assert not unknown, f"Add these to TARGET_SECRET_KEYS (redaction.py) if they are credentials, or to PLAIN_FIELDS: {unknown}"


# -- change log --------------------------------------------------------------------------------
def test_bulk_changes_are_in_the_change_log():
    """A bulk update passes by the session events that write the change log."""
    wrong = []
    for path in sorted((BACKEND / "app" / "routes").glob("*.py")):
        for function in functions(tree_of(path)):
            bulk = [c for c in calls(function, "update") if any(k.arg == "synchronize_session" for k in c.keywords)
                    or calls(c.func, "query")]
            if bulk and not (calls(function, "record") or calls(function, "summary")):
                wrong.append(f"{path.name}: {function.name}")
    assert not wrong, f"Call audit.record in the same function: {wrong}"


# -- database ----------------------------------------------------------------------------------
def test_every_model_file_is_registered():
    files = {p.stem for p in (BACKEND / "app" / "models").glob("*.py")} - {"__init__", "registry"}
    loaded = {a.name for n in ast.walk(tree_of(BACKEND / "app" / "models" / "registry.py"))
              if isinstance(n, ast.ImportFrom) for a in n.names}
    assert files == loaded, "Import the model in app/models/registry.py, or its table is missing in a new database"


def test_migrations_only_add():
    """The version before must still work with the database after a rollback."""
    wrong = []
    for path in sorted((BACKEND / "app" / "migrations" / "versions").glob("[0-9]*.py")):
        upgrade = next(f for f in functions(tree_of(path)) if f.name == "upgrade")
        for call in ast.walk(upgrade):
            name = getattr(getattr(call, "func", None), "attr", "")
            text = " ".join(str(c.value) for c in ast.walk(call) if isinstance(c, ast.Constant)) if name == "execute" else ""
            if name in ("drop_column", "drop_table", "rename_table") or re.search(r"\b(DROP (TABLE|COLUMN)|RENAME)\b", text, re.I) \
                    or any(k.arg == "new_column_name" for k in getattr(call, "keywords", [])):
                wrong.append(f"{path.name}:{call.lineno}")
    assert not wrong, f"Do not drop or rename in upgrade(): {wrong}"


#: Tables that people fill, or with one row per thing that exists. All others need a rule in retention.py.
STAYS_SMALL = {
    "certificate_warnings", "credentials", "hcp_tenants", "incidents", "maintenance", "maintenance_targets", "notifications",
    "report_schedules", "settings", "status_pages", "targets", "users", "vault_keys",
}


def test_every_growing_table_is_purged():
    purge = "".join((BACKEND / "app" / "services" / name).read_text(encoding="utf-8") for name in ("retention.py", "history.py"))
    models = {m.local_table.name: m.class_.__name__ for m in Base.registry.mappers}
    missing = [t for t in Base.metadata.tables if t not in STAYS_SMALL and models.get(t, "?") not in purge]
    assert not missing, f"Add a rule in services/retention.py, or list the table in STAYS_SMALL: {missing}"


# -- jobs --------------------------------------------------------------------------------------
def test_a_periodic_job_never_runs_twice_at_once():
    jobs = [c for path in SOURCES for c in calls(tree_of(path), "add_job")]
    assert len(jobs) > 5
    for job in jobs:
        given = {k.arg: getattr(k.value, "value", None) for k in job.keywords}
        assert given.get("max_instances") == 1 and given.get("coalesce") is True, (
            f"add_job at line {job.lineno} needs max_instances=1 and coalesce=True")


# -- the same thing in the server and on the page ----------------------------------------------
def frontend(name):
    return (FRONTEND / name).read_text(encoding="utf-8")


def quoted(text):
    return re.findall(r"'([^']+)'", text)


def monitor_types():
    check = next(f for f in functions(tree_of(BACKEND / "worker" / "tasks.py")) if f.name == "execute_checker")
    return {c.comparators[0].value for c in ast.walk(check)
            if isinstance(c, ast.Compare) and getattr(c.left, "id", "") == "t_type"}


def test_the_form_offers_every_monitor_type():
    form = frontend("components/MonitorModal.tsx")
    missing = [t for t in monitor_types() if f'<option value="{t}"' not in form]
    assert not missing, f"MonitorModal.tsx does not offer {missing}"


@pytest.mark.parametrize("name", ["components/HostResources.tsx", "components/MonitorDetail.tsx", "components/MonitorModal.tsx"])
def test_pages_know_the_types_with_real_percentages(name):
    lists = [set(quoted(found)) for found in re.findall(r"\[('snmp'[^\]]*)\]", frontend(name))]
    assert lists, f"{name} has no list of these types any more: change this test"
    for listed in lists:
        assert listed == thresholds.RESOURCE_METRIC_TYPES


def test_types_with_metrics():
    assert thresholds.RESOURCE_METRIC_TYPES <= dashboard._METRIC_TYPES <= monitor_types()


def test_causes_of_an_incident():
    listed = re.search(r"export const CAUSES = \[(.*?)\]", frontend("components/IncidentsPage.tsx")).group(1)
    assert tuple(quoted(listed)) == incident.CAUSES


# -- release notes -----------------------------------------------------------------------------
_CODE_PREFIXES = ("backend/app/", "backend/worker/", "frontend/src/")


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8")


def _porcelain_paths(output):
    paths = set()
    for line in output.splitlines():
        if len(line) < 4:
            continue
        entry = line[3:]
        if " -> " in entry:
            entry = entry.split(" -> ", 1)[1]
        paths.add(entry.strip('"').replace("\\", "/"))
    return paths


def test_changelog_is_updated_for_code_changes():
    repo = BACKEND.parent
    if not (repo / ".git").exists() or shutil.which("git") is None:
        pytest.skip("Not a git checkout")

    status = _git(repo, "status", "--porcelain")
    if status.returncode != 0:
        pytest.skip("git status unavailable")
    dirty = _porcelain_paths(status.stdout)
    if any(p.startswith(_CODE_PREFIXES) for p in dirty):
        head_diff = _git(repo, "diff", "--name-only", "HEAD")
        changed = dirty | {p.replace("\\", "/") for p in head_diff.stdout.splitlines() if p}
        assert "CHANGELOG.md" in changed, (
            "Update CHANGELOG.md in words for users when changing backend/app/, backend/worker/, or frontend/src/"
        )
        return

    base_env = os.environ.get("GITHUB_BASE_REF")
    if base_env:
        base = f"origin/{base_env}"
    else:
        branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
        if branch in ("", "main", "HEAD"):
            return
        base = "main"
    if _git(repo, "rev-parse", "--verify", base).returncode != 0:
        return
    diff = _git(repo, "diff", "--name-only", f"{base}...HEAD")
    if diff.returncode != 0:
        return
    changed = {p.replace("\\", "/") for p in diff.stdout.splitlines() if p}
    if any(p.startswith(_CODE_PREFIXES) for p in changed):
        assert "CHANGELOG.md" in changed, (
            "Update CHANGELOG.md in words for users when changing backend/app/, backend/worker/, or frontend/src/"
        )
