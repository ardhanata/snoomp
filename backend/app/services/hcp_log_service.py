"""
HCP access logs: fetch the package HCP prepares and turn it into hourly traffic figures.

Record layout (https://hcplogs.readthedocs.io/en/latest/45_logstructure.html):

    client - user [08/Dec/2015:07:28:44 +0100] "GET /bucket/key HTTP/1.1" 200 575 tenant@hs3 166

The number after the status is the size of the returned content, so uploads are not in these
figures. The last one is the time HCP needed, in milliseconds.
"""
import asyncio
import bz2
import contextlib
import datetime
import functools
import gzip
import heapq
import logging
import lzma
import math
import re
import tarfile
import tempfile
import threading
import uuid
import zipfile
from collections import Counter
from typing import Any, BinaryIO, Callable, Dict, Iterator, Optional, Set, Tuple
from urllib.parse import unquote

import httpx
from sqlalchemy import insert
from sqlalchemy.orm import Session

from app.models.hcp import HcpTenant
from app.models.hcp_stream import HcpLogIngestJob, HcpStreamAggregate
from app.services.hcp_service import NAME, generate_hcp_auth_header

logger = logging.getLogger(__name__)

#: HCP runs on this time, and so do the days in its logs. The container runs on UTC.
WIB = datetime.timezone(datetime.timedelta(hours=7))
#: Hours (WIB) of the daily read. The later ones do something only if no earlier one succeeded.
DAILY_HOURS = (2, 3, 4)
#: A read that started at the last of these hours is finished by now.
DAILY_CHECK_HOUR = 6

POLL_SECONDS = 10
GIVE_UP_AFTER = datetime.timedelta(hours=1)
#: HCP refuses or drops a connection now and then; that must not end an hour of waiting.
CONNECT_PATIENCE = datetime.timedelta(minutes=5)
#: How long HCP may report that it is doing nothing after it was asked to prepare the logs.
IDLE_PATIENCE = datetime.timedelta(minutes=2)
ACTIVE = ("pending", "preparing", "ready", "downloading", "parsing")

#: Slowest requests kept per ingest, and kinds of error kept per status.
KEEP = 50
KEEP_ERRORS = 10
#: Safety bounds for untrusted/corrupted log archives and cardinality explosions.
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024
MAX_LINE_BYTES = 64 * 1024
MAX_ARCHIVE_ENTRIES = 50_000
MAX_GROUPS = 100_000
MAX_ERRORS = 100_000
OTHER = "(other)"
#: Path of Snoomp's own reachability probe, which must not count as traffic.
PROBE_PATH = "/rest/.snoomp-probe-check"

BUCKET_LIST = "(bucket list)"
UNKNOWN_BUCKET = "(unknown bucket)"

_RECORD = re.compile(
    r'^(?P<ip>\S{1,64}) \S{1,64} (?P<user>\S{1,255}) \[(?P<time>[^\]]{1,64})\] '
    r'"(?P<method>[A-Za-z]{1,16}) (?P<path>[^"]*?)(?: HTTP/[\d.]{1,8})?" '
    r'(?P<status>\d{3}) (?P<size>\d{1,18}|-) (?P<target>\S{1,512})(?: (?P<ms>\d{1,12}))?$'
)

_running: Set[str] = set()
_start_lock = threading.Lock()


# -- one record ------------------------------------------------------------------------------
@functools.lru_cache(maxsize=4096)
def _minute(day_and_minute: str, zone: str) -> Tuple[datetime.datetime, datetime.date]:
    local = datetime.datetime.strptime(f"{day_and_minute} {zone}", "%d/%b/%Y:%H:%M %z")
    return local.astimezone(datetime.timezone.utc).replace(tzinfo=None), local.date()


def parse_time(text: str) -> Tuple[datetime.datetime, datetime.date]:
    """'08/Dec/2015:07:28:44 +0100' as naive UTC, and the day it was on HCP."""
    moment, zone = text.split(" ")
    minute, day = _minute(moment[:17], zone)
    return minute + datetime.timedelta(seconds=int(moment[18:20])), day


def _valid_name(value: Optional[str]) -> bool:
    return bool(value) and len(value) <= 255 and bool(NAME.fullmatch(value))


def _place(target: str, path: str, known: Dict[str, Set[str]]) -> Tuple[str, str]:
    """
    Tenant and bucket of a record.

    REST and Swift log '<namespace>.<tenant>'. S3 logs only '<tenant>@hs3'; there the bucket is
    the first part of the path.
    """
    name = target.split("@")[0]
    if name.startswith("."):
        return "(none)", UNKNOWN_BUCKET
    if "." in name:
        bucket, tenant = name.split(".", 1)
        return (
            tenant if _valid_name(tenant) else "(none)",
            bucket if _valid_name(bucket) else UNKNOWN_BUCKET,
        )
    if name in ("", "-") or not _valid_name(name):
        return "(none)", UNKNOWN_BUCKET
    bucket = unquote(path.lstrip("/").split("/", 1)[0])
    if not bucket:
        return name, BUCKET_LIST
    if not _valid_name(bucket):
        return name, UNKNOWN_BUCKET
    # With the bucket in the host name, the path starts with the object instead.
    if known.get(name) and bucket not in known[name]:
        return name, UNKNOWN_BUCKET
    return name, bucket


def parse_record(line: str, known: Optional[Dict[str, Set[str]]] = None) -> Optional[Dict[str, Any]]:
    """One line of the HTTP gateway log, or None if it is not one."""
    if "\x00" in line:
        return None
    match = _RECORD.match(line)
    if not match:
        return None
    try:
        when, day = parse_time(match["time"])
        status_code = int(match["status"])
        bytes_out = int(match["size"]) if match["size"].isdigit() else 0
        duration_ms = int(match["ms"] or 0)
    except (ValueError, IndexError, OverflowError):
        return None
    # The query can hold signatures and tokens.
    path = match["path"].split("?", 1)[0]
    tenant, bucket = _place(match["target"], path, known or {})
    return {
        "time": when,
        "day": day,
        "client_ip": match["ip"],
        "user": "" if match["user"] == "-" else match["user"],
        "method": match["method"].upper(),
        "path": path,
        "status_code": status_code,
        "bytes_out": bytes_out,
        "duration_ms": duration_ms,
        "tenant_name": tenant,
        "namespace_name": bucket,
    }


# -- durations -------------------------------------------------------------------------------
def _rounded(ms: int) -> int:
    """Two significant digits: percentiles stay within 5% and the stored counts stay small."""
    if ms < 100:
        return ms
    step = 10 ** (int(math.log10(ms)) - 1)
    return int(round(ms / step) * step)


def percentile(counts: Counter, share: float) -> Optional[int]:
    total = sum(counts.values())
    if not total:
        return None
    seen = 0
    for value in sorted(counts):
        seen += counts[value]
        if seen >= share * total:
            return value
    return max(counts)


_QUERY_STRING = re.compile(r"\?[^\"\r\n]*?(?=\s+HTTP/|\s*\"|$)")
_URL_USERINFO = re.compile(r"://[^/@\s]+@")
_SECRET_KV = re.compile(
    r"(?i)\b(authorization|cookie|set-cookie)\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|[^\"\r\n,;]+)"
    r"|\b(x-auth-token|x-amz-signature|x-amz-security-token|"
    r"signature|token|secret|password|apikey|api_key)\s*[:=]\s*(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_CTRL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")
MAX_MATCHED_FILES = 30
MAX_SKIPPED_FILES = 20
MAX_UNREADABLE_SAMPLES = 5
MAX_SAMPLES_PER_FILE = 2


def _sanitize_sample(line: str) -> str:
    cleaned = _CTRL_CHARS.sub(" ", line)
    cleaned = _URL_USERINFO.sub("://***@", cleaned)
    cleaned = _QUERY_STRING.sub("?...", cleaned)
    cleaned = _SECRET_KV.sub(lambda m: f"{m.group(1) or m.group(2)}=***", cleaned)
    if len(cleaned) > 400:
        return f"{cleaned[:220]}...[{len(cleaned)} chars]...{cleaned[-160:]}"
    return cleaned


# -- the package -----------------------------------------------------------------------------
class Traffic:
    """Adds up records one by one, so a day of logs does not have to fit in memory."""

    def __init__(self, known: Dict[str, Set[str]], first_day: Optional[datetime.date] = None) -> None:
        self.known = known
        self.first_day = first_day
        self.groups: Dict[tuple, Dict[str, Any]] = {}
        self.errors: Dict[tuple, Dict[str, Any]] = {}
        self.slowest: list = []
        self.records = self.unreadable = self.broken_archives = 0
        self.uncompressed_bytes = self.archive_entries = 0
        self.skipped_old_days = self.skipped_internal = self.oversized_lines = 0
        self.matched_files: list = []
        self.matched_file_count = 0
        self.skipped_files: list = []
        self.skipped_file_count = 0
        self.unreadable_samples: list = []
        self._sample_counts: Counter = Counter()
        self.first: Optional[datetime.datetime] = None
        self.last: Optional[datetime.datetime] = None

    def _record_sample(self, source: str, line: str) -> None:
        if len(self.unreadable_samples) >= MAX_UNREADABLE_SAMPLES:
            return
        key = source[:255]
        if self._sample_counts[key] >= MAX_SAMPLES_PER_FILE:
            return
        self._sample_counts[key] += 1
        self.unreadable_samples.append((key, _sanitize_sample(line)))

    def add_line(self, line: str, source: str = "") -> None:
        if not line or line.startswith("#"):
            return
        record = parse_record(line, self.known)
        if record is None:
            self.unreadable += 1
            self._record_sample(source, line)
            return
        path = record["path"]
        if path == PROBE_PATH or path == "/mapi" or path.startswith("/mapi/"):
            self.skipped_internal += 1
            return
        # HCP adds whole files, so the package starts with an incomplete part of earlier days.
        if self.first_day and record["day"] < self.first_day:
            self.skipped_old_days += 1
            return
        self.records += 1
        when = record["time"]
        self.first = min(self.first or when, when)
        self.last = max(self.last or when, when)

        hour = when.replace(minute=0, second=0, microsecond=0)
        place = (record["tenant_name"], record["namespace_name"])
        group_key = (hour, *place, record["client_ip"], record["method"], record["status_code"])
        if group_key not in self.groups and len(self.groups) >= MAX_GROUPS:
            candidate = (hour, *place, OTHER, record["method"], record["status_code"])
            if candidate in self.groups:
                group_key = candidate
            else:
                group_key = (hour, OTHER, OTHER, OTHER, OTHER, record["status_code"])
                if group_key not in self.groups:
                    group_key = (hour, OTHER, OTHER, OTHER, OTHER, 0)
        group = self.groups.setdefault(
            group_key,
            {"requests": 0, "bytes": 0, "ms": 0, "durations": Counter()},
        )
        group["requests"] += 1
        group["bytes"] += record["bytes_out"]
        group["ms"] += record["duration_ms"]
        group["durations"][_rounded(record["duration_ms"])] += 1

        if record["status_code"] >= 400:
            # Not per path: a thousand failing uploads are a thousand paths and one problem.
            error_key = (*place, record["status_code"], record["method"], record["user"])
            if error_key not in self.errors and len(self.errors) >= MAX_ERRORS:
                error_key = (OTHER, OTHER, record["status_code"], record["method"], OTHER)
            error = self.errors.setdefault(error_key, {"count": 0, "last": when})
            error["count"] += 1
            if when >= error["last"]:
                error["last"], error["path"] = when, path

        item = (record["duration_ms"], self.records, record)
        if len(self.slowest) < KEEP:
            heapq.heappush(self.slowest, item)
        elif item[0] > self.slowest[0][0]:
            heapq.heapreplace(self.slowest, item)

    def findings(self) -> Dict[str, Any]:
        errors = sorted(self.errors.items(), key=lambda e: -e[1]["count"])
        # Per status, so that a few 413 are not lost behind thousands of 403.
        kept: list = []
        per_status: Counter = Counter()
        for (tenant, bucket, status, method, user), error in errors:
            per_status[status] += 1
            if per_status[status] <= KEEP_ERRORS:
                kept.append({
                    "tenant_name": tenant, "namespace_name": bucket, "status_code": status, "method": method,
                    "path": error["path"][:500], "user_name": user, "count": error["count"],
                    "last_seen": error["last"].isoformat() + "Z",
                })
        slowest = [
            {**{k: r[k] for k in ("tenant_name", "namespace_name", "client_ip", "method", "status_code",
                                  "duration_ms", "bytes_out")},
             "path": r["path"][:500], "time": r["time"].isoformat() + "Z"}
            for _, _, r in sorted(self.slowest, key=lambda s: (-s[0], s[1]))
        ]
        return {"errors": kept, "slowest": slowest}


_OPENERS = ((b"\x1f\x8b", gzip.open), (b"\xfd7zXZ", lzma.open), (b"BZh", bz2.open))


def _read(name: str, data: BinaryIO, traffic: Traffic, depth: int = 0) -> None:
    """Walk through archives inside archives down to the HTTP gateway logs."""
    lowered = name.lower()
    # The package also holds the logs of the management API and console, which are not data access.
    if "mapi_gateway" in lowered or "admin_request" in lowered or depth > 6:
        return
    try:
        if lowered.endswith(".zip"):
            with zipfile.ZipFile(data) as package:
                for member in package.infolist():
                    if not member.is_dir():
                        traffic.archive_entries += 1
                        if traffic.archive_entries > MAX_ARCHIVE_ENTRIES:
                            raise IngestError("The log package contains too many files")
                        with package.open(member) as inner:
                            _read(f"{name}/{member.filename}", inner, traffic, depth + 1)
        elif re.search(r"\.(tar(\.\w+)?|tgz|txz)$", lowered):
            with tarfile.open(fileobj=data, mode="r:*") as archive:
                for entry in archive:
                    if not entry.isfile():
                        continue
                    traffic.archive_entries += 1
                    if traffic.archive_entries > MAX_ARCHIVE_ENTRIES:
                        raise IngestError("The log package contains too many files")
                    inner = archive.extractfile(entry)
                    if inner:
                        with inner:
                            _read(f"{name}/{entry.name}", inner, traffic, depth + 1)
        elif "access" in lowered.rsplit("/", 1)[-1] or "request" in lowered:
            traffic.matched_file_count += 1
            if len(traffic.matched_files) < MAX_MATCHED_FILES:
                traffic.matched_files.append(name)
            head = data.read(6)
            data.seek(0)
            opener = next((o for magic, o in _OPENERS if head.startswith(magic)), None)
            with opener(data) if opener else contextlib.nullcontext(data) as stream:
                while True:
                    chunk = stream.readline(MAX_LINE_BYTES + 1)
                    if not chunk:
                        break
                    traffic.uncompressed_bytes += len(chunk)
                    if traffic.uncompressed_bytes > MAX_UNCOMPRESSED_BYTES:
                        raise IngestError("The log package exceeds the maximum uncompressed size limit")
                    if len(chunk) > MAX_LINE_BYTES and not chunk.endswith(b"\n"):
                        traffic.unreadable += 1
                        traffic.oversized_lines += 1
                        traffic._record_sample(name, f"<oversized line > {MAX_LINE_BYTES}B> " + chunk[:200].decode("utf-8", "replace"))
                        while True:
                            rest = stream.readline(MAX_LINE_BYTES)
                            if not rest:
                                break
                            traffic.uncompressed_bytes += len(rest)
                            if traffic.uncompressed_bytes > MAX_UNCOMPRESSED_BYTES:
                                raise IngestError("The log package exceeds the maximum uncompressed size limit")
                            if rest.endswith(b"\n"):
                                break
                        continue
                    traffic.add_line(chunk.decode("utf-8", "replace").strip(), source=name)
        else:
            traffic.skipped_file_count += 1
            if len(traffic.skipped_files) < MAX_SKIPPED_FILES:
                traffic.skipped_files.append(name)
    except (tarfile.TarError, zipfile.BadZipFile, lzma.LZMAError, OSError, EOFError) as exc:
        traffic.broken_archives += 1
        logger.warning("HCP log package: %s could not be read: %s", name, exc)


def read_package(
    package: BinaryIO, known: Dict[str, Set[str]], first_day: Optional[datetime.date] = None,
) -> Traffic:
    traffic = Traffic(known, first_day)
    _read("package.zip", package, traffic)
    return traffic


def store(db: Session, hcp_id: str, traffic: Traffic) -> None:
    """Replace the hours the package covers, so reading the same logs twice changes nothing."""
    if not traffic.records or not traffic.groups:
        return
    if traffic.broken_archives > 0:
        present_hours = list({key[0] for key in traffic.groups})
        db.query(HcpStreamAggregate).filter(
            HcpStreamAggregate.hcp_id == hcp_id,
            HcpStreamAggregate.interval_start.in_(present_hours),
        ).delete(synchronize_session=False)
    else:
        first_hour = min(key[0] for key in traffic.groups)
        last_hour = max(key[0] for key in traffic.groups)
        db.query(HcpStreamAggregate).filter(
            HcpStreamAggregate.hcp_id == hcp_id,
            HcpStreamAggregate.interval_start >= first_hour,
            HcpStreamAggregate.interval_start <= last_hour,
        ).delete(synchronize_session=False)
    rows = [
        {
            "id": str(uuid.uuid4()),
            "hcp_id": hcp_id,
            "tenant_name": tenant,
            "namespace_name": bucket,
            "client_ip": client,
            "http_method": method,
            "status_class": f"{status // 100}xx",
            "status_code": status,
            "requests_count": group["requests"],
            "bytes_out": float(group["bytes"]),
            "duration_ms_avg": group["ms"] / group["requests"],
            "duration_counts": {str(ms): n for ms, n in group["durations"].items()},
            "interval_start": hour,
            "interval_end": min(hour + datetime.timedelta(hours=1), traffic.last + datetime.timedelta(seconds=1)),
        }
        for (hour, tenant, bucket, client, method, status), group in traffic.groups.items()
    ]
    if rows:
        db.execute(insert(HcpStreamAggregate), rows)


# -- the job ---------------------------------------------------------------------------------
def _known_buckets(hcp: HcpTenant) -> Dict[str, Set[str]]:
    known: Dict[str, Set[str]] = {}
    for bucket in (hcp.metrics_cache or {}).get("namespaces") or []:
        known.setdefault(bucket.get("tenant_name") or hcp.tenant_name, set()).add(bucket.get("name"))
    return known


def _client(hcp: HcpTenant, timeout: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=f"https://{hcp.host}:{hcp.port}", verify=not hcp.ignore_tls, timeout=timeout,
        headers={"Authorization": generate_hcp_auth_header(hcp.username, hcp.password)},
    )


def _reason(response: httpx.Response) -> str:
    message = response.headers.get("x-hcp-errormessage")
    return f"{message} (HTTP {response.status_code})" if message else f"HTTP {response.status_code}"


class IngestError(Exception):
    """The message is shown on the page."""


async def _send(
    client: httpx.AsyncClient, request: httpx.Request, step: str, stream: bool = False,
    waiting: Optional[Callable[[str], None]] = None,
) -> httpx.Response:
    """Send a request, trying again for a few minutes while HCP cannot be reached."""
    # Anything may be read twice. The other requests are repeated only if they never arrived.
    again = httpx.TransportError if request.method == "GET" else (httpx.ConnectError, httpx.ConnectTimeout)
    deadline = datetime.datetime.utcnow() + CONNECT_PATIENCE
    while True:
        try:
            return await client.send(request, stream=stream)
        except httpx.TransportError as exc:
            kind = "did not answer" if isinstance(exc, httpx.TimeoutException) else f"has no connection ({exc})"
            problem = f"HCP ({request.url.host}:{request.url.port or 443}) {kind} ({step})"
            logger.warning("HCP log ingest: %s", problem)
            if not isinstance(exc, again) or datetime.datetime.utcnow() >= deadline:
                raise IngestError(problem) from exc
        if waiting:
            waiting(f"{problem}. Snoomp tries again")
        await asyncio.sleep(POLL_SECONDS)


async def _package_status(client: httpx.AsyncClient, waiting: Callable[[str], None]) -> Dict[str, Any]:
    request = client.build_request("GET", "/mapi/logs", headers={"Accept": "application/json"})
    response = await _send(client, request, "log status", waiting=waiting)
    if not response.is_success:
        raise IngestError(f"HCP did not send the log status: {_reason(response)}")
    return response.json()


def _busy(status: Dict[str, Any]) -> bool:
    return bool(status.get("readyForStreaming") or status.get("started") or status.get("streamingInProgress"))


# Both request bodies are the ones of the HCP SDK (hcpsdk.mapi.logs). HCP answers 400 to others.
def _prepare_body(first: datetime.date, last: datetime.date) -> str:
    return (f"{_XML}<logPrepare><startDate>{first:%m/%d/%Y}</startDate>"
            f"<endDate>{last:%m/%d/%Y}</endDate></logPrepare>")


_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_DOWNLOAD_BODY = f"{_XML}<logDownload><snodes></snodes><content>ACCESS</content></logDownload>"


async def _prepare(
    client: httpx.AsyncClient, first: datetime.date, last: datetime.date, waiting: Callable[[str], None],
) -> None:
    request = client.build_request(
        "POST", "/mapi/logs/prepare", headers={"Content-Type": "application/xml"},
        content=_prepare_body(first, last),
    )
    response = await _send(client, request, "log preparation", waiting=waiting)
    if response.is_success:
        return
    # 400 is also the answer when a package is being prepared already, which is as good.
    if response.status_code == 400 and _busy(await _package_status(client, waiting)):
        return
    raise IngestError(f"HCP did not prepare the logs: {_reason(response)}")


def _own_package(db: Session, job: HcpLogIngestJob) -> Optional[Dict[str, Any]]:
    """The package an earlier ingest left on HCP, if any."""
    earlier = db.query(HcpLogIngestJob).filter(
        HcpLogIngestJob.hcp_id == job.hcp_id, HcpLogIngestJob.id != job.id,
    ).order_by(HcpLogIngestJob.started_at.desc())
    for old in earlier:
        if "package" in (old.findings or {}):
            return old.findings["package"]
        if old.status == "completed":
            # Before packages were recorded, every ingest that finished left one behind.
            return {}
        # Failed before it asked for a package, so the answer is in an older one.
    return None


async def _discard(client: httpx.AsyncClient, waiting: Callable[[str], None]) -> None:
    """
    Remove the prepared package from HCP. The logs themselves stay.

    HCP keeps offering a package after it was downloaded, so without this the next ingest would
    read the same logs again.
    """
    request = client.build_request("POST", "/mapi/logs", params={"cancel": ""})
    response = await _send(client, request, "log removal", waiting=waiting)
    if not response.is_success:
        raise IngestError(f"HCP did not remove the prepared logs: {_reason(response)}")


async def ingest(hcp: HcpTenant, job: HcpLogIngestJob, db: Session) -> None:
    def progress(status: str, message: Optional[str] = None) -> None:
        job.status, job.error_message = status, message
        db.commit()

    def waiting(message: str) -> None:
        progress(job.status, message)

    def remember(package: Optional[Dict[str, Any]]) -> None:
        job.findings = {**(job.findings or {}), "package": package}
        db.commit()

    today = datetime.datetime.now(WIB).date()
    first_day = today - datetime.timedelta(days=1)

    deadline = datetime.datetime.utcnow() + GIVE_UP_AFTER
    async with _client(hcp, 15.0) as client:
        status = await _package_status(client, waiting)
        if _busy(status):
            # HCP holds one package at a time. One that someone prepared in the console is theirs.
            if _own_package(db, job) is None:
                raise IngestError("HCP holds logs that are not from Snoomp. "
                                  "Download or cancel them in the HCP console")
            await _discard(client, waiting)
        remember({"first_day": first_day.isoformat()})
        await _prepare(client, first_day, today, waiting)
        progress("preparing")
        idle_since: Optional[datetime.datetime] = None
        while True:
            status = await _package_status(client, waiting)
            if status.get("readyForStreaming") and not status.get("streamingInProgress"):
                break
            if status.get("error"):
                raise IngestError("HCP had an error during the log preparation")
            idle_since = None if _busy(status) else idle_since or datetime.datetime.utcnow()
            if idle_since and datetime.datetime.utcnow() - idle_since > IDLE_PATIENCE:
                raise IngestError("HCP did not start the log preparation")
            if datetime.datetime.utcnow() > deadline:
                raise IngestError("HCP did not prepare the logs in one hour")
            progress("preparing", "A different log download is active on HCP"
                     if status.get("streamingInProgress") else None)
            await asyncio.sleep(POLL_SECONDS)

    with tempfile.TemporaryFile() as package:
        progress("downloading")
        async with _client(hcp, httpx.Timeout(15.0, read=300.0)) as client:
            request = client.build_request("POST", "/mapi/logs/download", content=_DOWNLOAD_BODY,
                                           headers={"Accept": "*/*", "Content-Type": "application/xml"})
            response = await _send(client, request, "log download", stream=True, waiting=waiting)
            try:
                if not response.is_success:
                    raise IngestError(f"The download did not start: {_reason(response)}")
                async for chunk in response.aiter_bytes(131072):
                    if package.tell() + len(chunk) > MAX_DOWNLOAD_BYTES:
                        raise IngestError(f"The log package exceeds the {MAX_DOWNLOAD_BYTES // (1024 ** 2)} MB limit")
                    package.write(chunk)
            except httpx.TransportError as exc:
                raise IngestError(f"The download stopped after {package.tell() / 1024 ** 2:,.0f} MB. Try again") from exc
            finally:
                await response.aclose()
        progress("parsing")
        package.seek(0)
        traffic = read_package(package, _known_buckets(hcp), first_day)
        if traffic.unreadable > 0 or traffic.records == 0:
            logger.warning(
                "HCP log parse summary for %s: first_day=%s records=%d unreadable=%d oversized_lines=%d "
                "skipped_old_days=%d skipped_internal=%d broken_archives=%d matched_file_count=%d "
                "matched_files=%s skipped_file_count=%d skipped_files=%s",
                hcp.name,
                first_day.isoformat(),
                traffic.records,
                traffic.unreadable,
                traffic.oversized_lines,
                traffic.skipped_old_days,
                traffic.skipped_internal,
                traffic.broken_archives,
                traffic.matched_file_count,
                traffic.matched_files,
                traffic.skipped_file_count,
                traffic.skipped_files,
            )
            for source, sample in traffic.unreadable_samples:
                logger.warning("HCP log unparsed sample [%r]: %r", source, sample)

    store(db, hcp.id, traffic)
    db.commit()
    notes = []
    try:
        async with _client(hcp, 15.0) as client:
            await _discard(client, waiting)
        remember(None)
    except IngestError as exc:
        # The figures are fine; the next ingest removes the package.
        notes.append(str(exc))
    if traffic.broken_archives:
        notes.append(f"Snoomp cannot read {traffic.broken_archives} log file(s)")
    if traffic.unreadable:
        notes.append(f"{traffic.unreadable:,} line(s) have an unknown format")
    if not traffic.records:
        notes.insert(0, "The logs contain no requests")
    job.records_processed = traffic.records
    job.findings = {**(job.findings or {}), **traffic.findings()}
    job.completed_at = datetime.datetime.utcnow()
    progress("completed", "; ".join(notes) or None)


def _run(hcp_id: str, job_id: str) -> None:
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        hcp, job = db.get(HcpTenant, hcp_id), db.get(HcpLogIngestJob, job_id)
        if hcp is None or job is None:
            return
        try:
            asyncio.run(ingest(hcp, job, db))
        except Exception as exc:  # noqa: BLE001 — shown on the page
            db.rollback()
            if isinstance(exc, IngestError):
                logger.warning("HCP log ingest for endpoint %s failed: %s", hcp_id, exc)
                job.error_message = str(exc)
            else:
                logger.exception("HCP log ingest for endpoint %s failed unexpectedly", hcp_id)
                job.error_message = "Snoomp hit an unexpected error while reading the access logs."
            job.status = "failed"
            job.completed_at = datetime.datetime.utcnow()
            db.commit()
    except Exception:  # noqa: BLE001 — for example, the endpoint was removed meanwhile
        logger.exception("HCP log ingest %s ended unexpectedly", job_id)
    finally:
        _running.discard(job_id)
        db.close()


def _close_interrupted(db: Session, hcp_id: str) -> None:
    """A job whose thread is gone was cut off by a restart."""
    # Read before the query: a job that ends in between is still active in the result of the query.
    running = set(_running)
    for job in db.query(HcpLogIngestJob).filter(
        HcpLogIngestJob.hcp_id == hcp_id, HcpLogIngestJob.status.in_(ACTIVE),
    ):
        if job.id not in running and job.id not in _running:
            job.status = "failed"
            job.error_message = "Snoomp restarted during this task"
            job.completed_at = datetime.datetime.utcnow()
    db.commit()


def latest_job(db: Session, hcp_id: str) -> Optional[HcpLogIngestJob]:
    _close_interrupted(db, hcp_id)
    return (db.query(HcpLogIngestJob).filter(HcpLogIngestJob.hcp_id == hcp_id)
            .order_by(HcpLogIngestJob.started_at.desc()).first())


def start(db: Session, hcp: HcpTenant) -> HcpLogIngestJob:
    """Start reading the logs in the background, or return the job that already does."""
    with _start_lock:
        job = latest_job(db, hcp.id)
        if job is not None and job.status in ACTIVE:
            return job
        job = HcpLogIngestJob(id=str(uuid.uuid4()), hcp_id=hcp.id, status="preparing")
        # Before the commit: a reader that sees the job must not take it for an interrupted one.
        _running.add(job.id)
        db.add(job)
        db.commit()
    threading.Thread(target=_run, args=(hcp.id, job.id), name="hcp-log-ingest", daemon=True).start()
    return job


# -- the daily read --------------------------------------------------------------------------
def _not_read_today(db: Session, now: Optional[datetime.datetime]) -> Iterator[HcpTenant]:
    """Clusters without a successful read since the first hour of the daily read."""
    local = (now or datetime.datetime.now(WIB)).astimezone(WIB)
    since = local.replace(hour=DAILY_HOURS[0], minute=0, second=0, microsecond=0)
    since = since.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    # Only a system account can read the logs, not the account of one tenant.
    clusters = db.query(HcpTenant).filter(HcpTenant.enabled.is_(True), HcpTenant.is_cluster.is_(True))
    for hcp in clusters.all():
        if not db.query(HcpLogIngestJob.id).filter(
            HcpLogIngestJob.hcp_id == hcp.id, HcpLogIngestJob.status == "completed",
            HcpLogIngestJob.started_at >= since,
        ).first():
            yield hcp


def read_daily(now: Optional[datetime.datetime] = None) -> None:
    """Scheduled job: start the read of every cluster that still needs one today."""
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        for hcp in _not_read_today(db, now):
            try:
                start(db, hcp)
            except Exception:  # noqa: BLE001 — one endpoint must not stop the others
                db.rollback()
                logger.exception("The daily HCP log read did not start")
    finally:
        db.close()


def check_daily(now: Optional[datetime.datetime] = None) -> None:
    """Scheduled job: one warning per cluster if none of the daily reads succeeded."""
    from app.database import SessionLocal
    from app.services.hcp_sync import announce

    db = SessionLocal()
    try:
        for hcp in _not_read_today(db, now):
            job = latest_job(db, hcp.id)
            if job is not None and job.status in ACTIVE:
                reason = "The read is not complete"
            else:
                reason = job.error_message if job is not None and job.status == "failed" else "The read did not start"
            announce(hcp.id, hcp.name, hcp.host, [{
                "name": f"HCP {hcp.name} access logs", "old": "up", "new": "warning", "was_critical": False,
                "detail": f"Snoomp did not read the access logs today. {reason}",
            }], about="access logs")
    finally:
        db.close()
