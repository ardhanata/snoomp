"""
What Snoomp itself knows about the cause of a problem: the error of the first failed check, the other
checks of the same server, the monitors that failed at the same time, and the load just before.

A finding is evidence, not the recorded cause. A person confirms or corrects it.
"""
import datetime
import re
from typing import Any, Dict, Iterable, List, NamedTuple, Optional

from sqlalchemy import literal, or_, select, union_all
from sqlalchemy.orm import Session

from app.models.heartbeat import Heartbeat
from app.models.incident import Incident
from app.models.metrics import SystemMetrics
from app.models.target import Target, system_of
from app.services import thresholds
from app.services.settings_store import get_section

#: Problems that begin this close together probably have one cause.
TOGETHER = datetime.timedelta(minutes=3)
_BEFORE = datetime.timedelta(minutes=15)
_SITES = ("dc", "drc")
_DATABASES = ("db", "mongodb", "redis")
_LONGEST = 160
#: Other servers with a problem at the same time, from which it is not a problem of one server.
_WAVE = 5
#: Older incidents began just after the check that opened them.
_SAME_CHECK = datetime.timedelta(seconds=5)
_LOADS = (("cpu_crit", "CPU", "Server"), ("mem_crit", "Memory", "Server"), ("disk_crit", "Disk", "Storage"))


#: The slowest step of a slow answer, and what it points to.
_STEPS = (("Server", "Application"), ("DNS", "Network"), ("TCP", "Network"), ("TLS", "Network"),
          ("Remote Process", "Server"), ("PowerShell", "Server"))


class Reading(NamedTuple):
    text: str
    cause: Optional[str] = None
    #: No answer at all: the other checks decide between the service, the server and the network.
    silent: bool = False
    #: Slow answers: many at once point to what the monitors share.
    slow: bool = False


def _http(match: re.Match, _target: Target) -> Reading:
    code = int(match[1])
    if code in (502, 503, 504):
        return Reading(f"The web server or proxy answered, but the application behind it did not (HTTP {code}).", "Application")
    if code >= 500:
        return Reading(f"The application answered with an error (HTTP {code}).", "Application")
    if code in (401, 403):
        return Reading(f"The server refused the request of Snoomp (HTTP {code}).", "Change or release")
    if code == 404:
        return Reading("The address does not exist on the server (HTTP 404).", "Change or release")
    return Reading(f"The server answered with HTTP {code}.", "Application")


def _refused(_match: re.Match, target: Target) -> Reading:
    port = f" on port {target.port}" if target.port else ""
    return Reading(
        f"The server is on, but it refused the connection{port}: the service does not run, or its port is closed.",
        "Database" if target.type in _DATABASES else "Application")


def _limit(match: re.Match, _target: Target) -> Reading:
    # Older checks wrote "Phase Root Cause".
    what, _, step = match[1].replace("Phase Root Cause: ", "Slowest step: ").partition(", Slowest step: ")
    first = what.split(" ")[0].lower()
    text, cause = f"Above the limit: {what}.", {"disk": "Storage", "cpu": "Server", "memory": "Server"}.get(first)
    if first == "latency" and step:
        text += f" The slowest step was {step}."
        cause = next((c for name, c in _STEPS if step.startswith(name)), None)
    return Reading(text, cause, slow=first == "latency")


#: The first pattern that fits wins, so the exact ones come first.
_RULES = [(re.compile(pattern, re.IGNORECASE), reading) for pattern, reading in (
    (r"Windows service not running: (.+)", lambda m, _t: Reading(f"Required Windows service stopped: {m[1]}.", "Application")),
    (r"WinRM|WSMan|401 Unauthorized.*winrm", Reading("Windows WinRM refused the request or authentication failed. Check WinRM listener and credentials.", "Change or release")),
    (r"certificate has expired", Reading("The certificate has expired.", "Application")),
    (r"CERTIFICATE_VERIFY_FAILED", Reading("The certificate is not valid for this address, or its issuer is not trusted.", "Application")),
    (r"Unaccepted status code: (\d{3})", _http),
    (r"Threshold exceeded: (.+)", _limit),
    (r"No push received", Reading("The server stopped sending its data to Snoomp.", None, True)),
    (r"SSH Host Key Verification Failed|SSH host key",
     Reading("The SSH host key of this server changed or is not trusted. Verify the server identity before accepting it.", "Change or release")),
    (r"credentials? [^\n]{0,160}(?:monitor|permit|exist)|SSH private key", Reading("Snoomp cannot use the credential of this monitor. Examine its settings.", "Change or release")),
    (r"too many (clients|connections)|connection slots", Reading("The database has no free connections.", "Database")),
    (r"auth(entication)? failed|permission denied|WRONGPASS|NOAUTH|access denied|login failed",
     Reading("The server refused the sign-in of Snoomp. Its password can be changed or expired.", "Change or release")),
    (r"name or service not known|NXDOMAIN|not resolved|name resolution|no address associated|nodename nor|DNS query timeout|getaddrinfo",
     Reading("The name of the server was not found (DNS).", "Network")),
    (r"errno 111|connection refused|actively refused", _refused),
    (r"errno 11[23]|errno 101|no route|network is unreachable", Reading("There is no network path to the server.", "Network", True)),
    (r"reset by peer|disconnected|closed the connection|connection lost|errno 104", Reading("The server broke off the connection.", "Application")),
    (r"time[d]? ?out|no answer|unreachable|exited with code|errno 110|no response", Reading("The server did not answer.", None, True)),
)]


def read_error(error: str, target: Target) -> Reading:
    error = error[:2000]
    for pattern, reading in _RULES:
        match = pattern.search(error)
        if match:
            return reading(match, target) if callable(reading) else reading
    line = " ".join(error.split())
    return Reading(f"The check failed: {line[:_LONGEST]}{'…' if len(line) > _LONGEST else ''}")


def _names(names: List[str]) -> str:
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


class _Context:
    """The monitors and outages around the problems, read once for all of them."""

    def __init__(self, db: Session, moments: List[datetime.datetime]) -> None:
        self.db = db
        self.targets: Dict[str, Target] = {t.id: t for t in db.query(Target)}
        self.active = [t for t in self.targets.values() if t.enabled]
        self.problems = db.query(Incident.target_id, Incident.to_status, Incident.started_at, Incident.resolved_at).filter(
            Incident.to_status.notin_(("up", "off")), Incident.started_at <= max(moments) + TOGETHER,
            or_(Incident.resolved_at.is_(None), Incident.resolved_at >= min(moments) - TOGETHER)).all()
        self.outages = [p for p in self.problems if p.to_status == "down"]
        self.limits = get_section("thresholds", db)

    def down_at(self, moment: datetime.datetime) -> set:
        return {o.target_id for o in self.outages
                if o.started_at <= moment + TOGETHER and (o.resolved_at is None or o.resolved_at >= moment)}

    def began_with(self, moment: datetime.datetime) -> set:
        return {o.target_id for o in self.outages if abs(o.started_at - moment) <= TOGETHER}

    def wave(self, target: Target, moment: datetime.datetime) -> List[Target]:
        """Monitors of other servers with a problem of any kind that began at the same time."""
        ids = {p.target_id for p in self.problems if abs(p.started_at - moment) <= TOGETHER}
        return [t for t in self.active if t.id in ids and t.id != target.id and t.host != target.host]

    def errors(self, problems: List[Dict[str, Any]]) -> Dict[int, str]:
        """The first error of each problem, by its position."""
        queries = []
        for n, p in enumerate(problems):
            query = select(literal(n).label("n"), Heartbeat.error).where(
                Heartbeat.target_id == p["target_id"], Heartbeat.checked_at >= p["started_at"] - _SAME_CHECK,
                Heartbeat.status == p["status"], Heartbeat.error.isnot(None))
            if p["ended_at"]:
                query = query.where(Heartbeat.checked_at <= p["ended_at"])
            queries.append(query.order_by(Heartbeat.checked_at).limit(1))
        return dict(self._all(queries))

    def loads(self, problems: List[Dict[str, Any]]) -> Dict[int, Reading]:
        """What was above its critical limit on the server just before each outage, by its position."""
        servers: Dict[str, List[Target]] = {}
        for target in self.active:
            if target.type in thresholds.RESOURCE_METRIC_TYPES:
                servers.setdefault(target.host, []).append(target)
        queries = []
        for n, p in enumerate(problems):
            target = self.targets.get(p["target_id"])
            at = p["started_at"].replace(tzinfo=datetime.timezone.utc)
            for host in servers.get(target.host, [])[:2] if target and p["status"] == "down" else []:
                queries.append(select(
                    literal(n).label("n"), SystemMetrics.target_id, SystemMetrics.cpu_percent, SystemMetrics.mem_percent, SystemMetrics.disk_percent,
                ).where(
                    SystemMetrics.target_id == host.id, SystemMetrics.checked_at >= at - _BEFORE, SystemMetrics.checked_at <= at,
                ).order_by(SystemMetrics.checked_at.desc()).limit(1))
        found: Dict[int, Reading] = {}
        for n, target_id, *values in self._all(queries):
            limits = thresholds.resolve(self.targets[target_id].config_json, self.limits)
            for value, (key, name, cause) in zip(values, _LOADS):
                if value is not None and limits[key] is not None and value >= limits[key]:
                    found.setdefault(n, Reading(f"{name} was at {value:.0f}% just before.", cause))
        return found

    def _all(self, queries: list) -> list:
        """Many small queries in a few statements."""
        rows: list = []
        for start in range(0, len(queries), 300):
            parts = [select(q.subquery()) for q in queries[start:start + 300]]
            rows += self.db.execute(union_all(*parts)).all()
        return rows


def _around(context: _Context, target: Target, moment: datetime.datetime, reading: Reading, load: Optional[Reading]) -> List[Reading]:
    """What the other monitors say. The strongest evidence comes last, and its cause counts."""
    server = [t for t in context.active if t.host == target.host]
    others = [t for t in server if t.id != target.id and t.created_at <= moment]
    down = context.down_at(moment)
    found = []
    if others and reading.silent:
        answered = [t for t in others if t.id not in down]
        if answered:
            found.append(Reading(f"The server was on, because {_names([t.name for t in answered])} still answered.", "Application"))
        else:
            found.append(Reading("All checks of this server failed.", "Server"))
    if load:
        found.append(load)

    together = [t for t in context.active if t.id in context.began_with(moment) and t.id != target.id and t.host != target.host]
    if not together:
        if reading.silent and not found and len(context.active) > 3:
            found.append(Reading("Only this monitor failed, so look at this server and its service first.", "Server"))
        return found
    system = system_of(target.tags)
    members = [t for t in context.active if system and system_of(t.tags) == system]
    site = next((s for s in _SITES if s in (target.tags or [])), None)
    same_site = [t for t in together if site and site in (t.tags or [])]
    # Other servers failed too, so a silent server is not the cause by itself.
    cause = "Network" if reading.silent else None
    if len(together) + 1 >= 0.6 * len(context.active) and len(together) >= 2:
        found.append(Reading(f"{len(together) + 1} of {len(context.active)} monitors failed at the same time.", "Network"))
    elif len(members) >= 3 and all(t.id in down for t in members):
        found.append(Reading(f"All {len(members)} monitors of {system} failed at the same time.", cause))
    elif site and len(same_site) >= 2 and len(same_site) == len(together):
        found.append(Reading(f"{len(together)} other monitors failed at the same time, all at {site.upper()}.", cause))
    else:
        found.append(Reading(f"Failed at the same time: {_names([t.name for t in together])}.", cause if len(together) >= 2 else None))
    return found


def _wave(context: _Context, target: Target, moment: datetime.datetime) -> Optional[Reading]:
    """Many servers of more than one system at once: they share the path to Snoomp, not a server."""
    others = context.wave(target, moment)
    systems = {system_of(t.tags) for t in [target, *others]} - {None}
    if len({t.host for t in others}) < _WAVE or len(systems) < 2:
        return None
    return Reading(
        f"{len(others)} other monitors in {len(systems)} systems had a problem at the same time, so examine the network "
        "between them and Snoomp, and the Snoomp server.", "Network")


def explain(db: Session, problems: Iterable[Dict[str, Any]]) -> List[Optional[Dict[str, Optional[str]]]]:
    """
    A finding for each problem, in the same order. A problem has target_id, status, started_at and
    ended_at (naive UTC). None if its monitor is deleted.
    """
    problems = list(problems)
    if not problems:
        return []
    context = _Context(db, [p["started_at"] for p in problems])
    result: List[Optional[Dict[str, Optional[str]]]] = []
    errors, loads = context.errors(problems), context.loads(problems)
    for n, p in enumerate(problems):
        target, error = context.targets.get(p["target_id"]), errors.get(n)
        if target is None:
            result.append(None)
            continue
        reading = read_error(error, target) if error else Reading("The error of this check is not stored.")
        wave = _wave(context, target, p["started_at"]) if reading.silent or reading.slow else None
        if wave:
            evidence = [reading, wave]
        elif p["status"] == "down":
            evidence = [reading, *_around(context, target, p["started_at"], reading, loads.get(n))]
        else:
            evidence = [reading]
        cause = next((r.cause for r in reversed(evidence) if r.cause), None)
        result.append({"cause": cause, "text": " ".join(r.text for r in evidence)})
    return result


def moment(text: Optional[str]) -> Optional[datetime.datetime]:
    return datetime.datetime.fromisoformat(text.rstrip("Z")) if text else None


def add_to(db: Session, problems: List[Dict[str, Any]]) -> None:
    """Puts a `finding` on problems that have their times as text, as the pages get them."""
    for p, finding in zip(problems, explain(db, [
        {"target_id": p["target_id"], "status": p.get("status", "down"), "started_at": moment(p["started_at"]), "ended_at": moment(p.get("ended_at"))}
        for p in problems])):
        p["finding"] = finding
