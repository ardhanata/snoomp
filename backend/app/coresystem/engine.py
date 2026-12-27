#!/usr/bin/env python3
"""Collector + web server untuk dashboard eksekutif Core System (AppMan, read-only)."""
import gzip
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

ATTRIBUTES = {
    "cpu": "CPU Utilization",
    "mem": "Physical Memory Utilization",
    "swap": "Swap Memory Utilization",
    "disk": "Total Disk Utilization(%)",
}
# Titik tren baru dicatat setelah metrik sebagian besar server sudah masuk.
HISTORY_MIN_COVERAGE = 0.8
_MAX_RESPONSE_BYTES = 10 * 1024 * 1024
_URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s'\",)>]+", re.IGNORECASE)
_SECRET_QUERY_RE = re.compile(
    r"((?:^|[?&\s,;\"'(])(?:apikey|api_key|token|access_token|secret|password|pwd)=)[^&\s\"'),;]+",
    re.IGNORECASE,
)


def _scrub_secret(text, api_key=""):
    cleaned = str(text)
    if api_key:
        cleaned = cleaned.replace(api_key, "***")
        encoded = urllib.parse.quote_plus(api_key)
        if encoded != api_key:
            cleaned = cleaned.replace(encoded, "***")
        encoded_raw = urllib.parse.quote(api_key, safe="")
        if encoded_raw not in (api_key, encoded):
            cleaned = cleaned.replace(encoded_raw, "***")
    cleaned = _URL_RE.sub("<url>", cleaned)
    return _SECRET_QUERY_RE.sub(r"\1***", cleaned)


class AppManError(Exception):
    """Pesan error tidak boleh memuat URL, karena URL berisi API key."""


class RateLimiter:
    """Memberi jarak antar panggilan agar tidak melewati batas API per menit."""

    def __init__(self, per_minute):
        self.interval = 60.0 / per_minute
        self.next_slot = 0.0
        self.lock = threading.Lock()

    def wait(self):
        with self.lock:
            now = time.monotonic()
            slot = max(now, self.next_slot)
            self.next_slot = slot + self.interval
        time.sleep(slot - now)


class AppMan:
    def __init__(self, base_url, api_key, timeout=90, calls_per_minute=600):
        self.limiter = RateLimiter(min(calls_per_minute, 1000))
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        # AppMan ada di jaringan internal, jadi proxy dari environment diabaikan.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(self, method, **params):
        query = urllib.parse.urlencode(dict(params, apikey=self.api_key), safe=",")
        url = f"{self.base_url}/AppManager/json/{method}?{query}"
        self.limiter.wait()
        try:
            with self.opener.open(url, timeout=self.timeout) as response:
                body = response.read(_MAX_RESPONSE_BYTES).decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            raise AppManError(f"{method}: HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, socket.timeout) or "timed out" in str(reason):
                raise AppManError(f"{method}: tidak selesai dalam {self.timeout} detik") from None
            safe_reason = _scrub_secret(reason, self.api_key)
            raise AppManError(f"{method}: tidak bisa terhubung ({safe_reason})") from None
        try:
            data = json.loads(body, strict=False)
        except ValueError:
            raise AppManError(f"{method}: respons bukan JSON") from None
        code = str(data.get("response-code"))
        if code != "4000":
            raise AppManError(f"{method}: response-code {_scrub_secret(code, self.api_key)}")
        return data.get("response", {}).get("result", [])


def group_monitors(api, group_id, visited):
    """Monitor di dalam satu grup, termasuk subgrup."""
    if group_id in visited:
        return []
    visited.add(group_id)
    monitors = []
    for group in api.get("ListMGDetails", groupId=group_id):
        for item in (group.get("Monitors") or []) + (group.get("SubMonitorGroup") or []):
            resource_id = str(item.get("RESOURCEID", ""))
            if not resource_id:
                continue
            kind = str(item.get("TYPE") or item.get("Type") or "")
            if "group" in kind.lower():
                monitors.extend(group_monitors(api, resource_id, visited))
            else:
                monitors.append(item)
    return monitors


def percent(value):
    try:
        number = float(str(value).replace(",", "").replace("%", "").strip())
    except ValueError:
        return None
    return number if 0 <= number <= 100 else None


def parse_monitor(raw):
    attributes = {}
    for attribute in raw.get("Attribute") or []:
        name = str(attribute.get("DISPLAYNAME", "")).strip()
        attributes.setdefault(name, attribute.get("Value"))
    availability = str(raw.get("AVAILABILITYSTATUS", "")).strip().lower()
    health = str(raw.get("HEALTHSTATUS", "")).strip().lower()
    monitor = {
        "id": str(raw.get("RESOURCEID", "")),
        "name": str(raw.get("DISPLAYNAME") or raw.get("RESOURCENAME") or "?").strip(),
        "type": str(raw.get("TYPE", "")).strip(),
        "managed": str(raw.get("MANAGED", "true")).strip().lower() != "false",
        "availability": availability if availability in ("up", "down") else "unknown",
        "health": health if health in ("clear", "warning", "critical") else "unknown",
    }
    for key, name in ATTRIBUTES.items():
        monitor[key] = percent(attributes.get(name, ""))
    # Nilai monitor yang down adalah sisa poll lama, jadi tidak ikut dihitung.
    if monitor["availability"] == "down":
        for key in ATTRIBUTES:
            monitor[key] = None
    return monitor


def describe_empty(raw, monitor):
    """Untuk monitor yang tidak menghasilkan satu pun metrik: isi respons AppMan yang bukan atribut."""
    if monitor["availability"] == "down" or any(monitor[k] is not None for k in ATTRIBUTES):
        return ""
    attributes = raw.get("Attribute") or []
    names = sorted({str(a.get("DISPLAYNAME", "")).strip() for a in attributes})
    scalars = [f"{k}={str(v)[:40]}" for k, v in raw.items()
               if k != "Attribute" and isinstance(v, (str, int, float)) and str(v).strip()][:12]
    sample = ", ".join(n for n in names if n)[:120]
    return (f"respons: {len(attributes)} atribut"
            + (f" ({sample})" if sample else "")
            + (f"; {'; '.join(scalars)}" if scalars else ""))


def average(values):
    return round(sum(values) / len(values), 1) if values else None


def peak(monitors, key):
    candidates = [m for m in monitors if m[key] is not None]
    if not candidates:
        return None
    top = max(candidates, key=lambda m: m[key])
    return {"name": top["name"], "value": top[key]}


def count_status(monitors):
    return {
        "total": len(monitors),
        "up": sum(m["availability"] == "up" for m in monitors),
        "down": sum(m["availability"] == "down" for m in monitors),
        "unknown": sum(m["availability"] == "unknown" for m in monitors),
        "critical": sum(m["health"] == "critical" for m in monitors),
        "warning": sum(m["health"] == "warning" for m in monitors),
    }


def build_snapshot(config, systems):
    """systems: daftar (nama_sistem, daftar_monitor). Fungsi murni, tanpa I/O."""
    server_type = re.compile(config["serverTypePattern"], re.IGNORECASE)
    disk_prefixes = tuple(t.lower() for t in config["diskMonitorTypes"])
    # Awalan, supaya "Windows" mencakup "Windows 2012" dan "Windows 2016".
    disk_types = lambda t: t.lower().startswith(disk_prefixes)
    low, high = config["diskAboveExclusive"], config["diskBelowExclusive"]

    cards, attention, everything = [], [], {}
    details = []  # semua monitor per sistem, untuk popup rincian
    for system_name, monitors in systems:
        own_servers = [m for m in monitors if server_type.search(m["type"])]
        card = {"name": system_name, **count_status(monitors)}
        for key in ("cpu", "mem"):
            values = [m[key] for m in own_servers if m[key] is not None]
            card[key + "Avg"] = average(values)
            card[key + "Max"] = peak(own_servers, key)
            card[key + "Count"] = len(values)
        # Tren disk memakai server Linux, AIX, dan Windows dengan disk di atas 0 dan di bawah 80%.
        disk_values = [m["disk"] for m in own_servers
                       if disk_types(m["type"]) and m["disk"] is not None and low < m["disk"] < high]
        card["diskAvg"] = average(disk_values)
        card["diskMax"] = peak([m for m in own_servers if disk_types(m["type"]) and low < (m["disk"] or 0) < high], "disk")
        card["diskCount"] = len(disk_values)
        cards.append(card)

        for monitor in monitors:
            disk = monitor["disk"]
            if not (disk_types(monitor["type"]) and disk is not None and low < disk < high):
                disk = None  # popup memakai filter disk yang sama dengan panel
            details.append({**monitor, "system": system_name, "disk": disk,
                            "server": bool(server_type.search(monitor["type"]))})

            if monitor["id"] in everything:
                continue
            everything[monitor["id"]] = monitor
            if (monitor["availability"] != "up"
                    or monitor["health"] in ("critical", "warning")):
                attention.append({**monitor, "system": system_name})

    def severity(m):
        if m["availability"] == "down":
            return 0
        if m["health"] == "critical":
            return 1
        if m["health"] == "warning":
            return 2
        return 3

    return {
        "summary": count_status(list(everything.values())),
        "systems": cards,
        "attention": sorted(attention, key=lambda m: (severity(m), m["name"])),
        "monitors": details,
    }


class Collector:
    """Status monitor diambil cepat dari grup; metrik diambil per server secara paralel.

    Layar selalu dibangun dari data terakhir yang ada, jadi tidak perlu menunggu semua server.
    """

    def __init__(self, api, config, history_file, warehouse):
        self.api = api
        self.warehouse = warehouse
        self.import_folder = os.path.join(os.path.dirname(history_file) or ".", "import")
        self.members_file = os.path.join(os.path.dirname(history_file) or ".", "members.json")
        self.members_text = None
        self.config = config
        self.refresh = config.get("refreshSeconds", 60)
        self.status_every = config.get("statusSeconds", 30)
        self.workers = max(1, config.get("parallelRequests", 12))
        self.metric_ttl = config.get("metricExpireSeconds", 900)
        # Monitor yang di-unmanage di AppMan (MANAGED=false) dan monitor yang bukan server
        # (URL, database, dst.) dikeluarkan dari tampilan dan hitungan. Yang unmanaged dicek lebih jarang.
        self.exclude_unmanaged = config.get("excludeUnmanaged", True)
        # Down atau kritis baru tampil merah setelah bertahan selama ini (detik); sebelumnya tampil
        # sebagai peringatan ("warning") atau normal ("normal"). 0 = langsung merah.
        self.alarm_delay = config.get("alarmDelaySeconds", 600)
        self.alarm_pending_as = config.get("alarmPendingAs", "normal")
        self.bad_since = {}
        # Saat start, titik riwayat baru ditulis setelah setiap server disk di setiap sistem selesai dibaca
        # sekali, supaya hitungan sebagian tidak tercatat. Batas tunggu supaya satu server macet tidak menahan selamanya.
        self.warmup_limit = config.get("warmupSeconds", 600)
        self.started_at = time.time()
        self.warm = False
        self.only_servers = config.get("onlyServers", True)
        self.empty_refresh = config.get("unmanagedRefreshSeconds", 600)
        self.server_type = re.compile(config["serverTypePattern"], re.IGNORECASE)
        self.history_file = history_file
        self.history_ms = int(config.get("historyHours", 8) * 3600 * 1000)
        self.lock = threading.Lock()
        self.systems = []      # [(nama, [id])]
        self.items = {}        # id -> data ringkas dari ListMGDetails
        self.metrics = {}      # id -> (waktu, monitor)
        self.attempted = {}    # id -> waktu percobaan terakhir
        self.in_flight = set()
        self.failed = set()
        self.status_time = None
        self.error = None
        self.cycle = []        # lama tiap panggilan, untuk log
        self.history = []
        try:
            with open(history_file, encoding="utf-8") as handle:
                self.history = json.load(handle)
        except (OSError, ValueError):
            pass
        # Keadaan terakhir (status dan metrik) disimpan berkala, supaya setelah restart layar langsung
        # menampilkan nilai terakhir sambil data baru diambil, bukan layar kosong.
        self.state_file = os.path.join(os.path.dirname(history_file) or ".", "state.json")
        self.state_every = config.get("stateSaveSeconds", 60)
        self.state_saved = 0.0
        self.got_status = False
        self.restored = set()  # id yang metriknya masih dari state.json, belum diambil ulang
        self.load_state(config.get("stateMaxAgeHours", 24) * 3600)

    # -- keadaan tersimpan --------------------------------------------------
    def load_state(self, max_age):
        try:
            with open(self.state_file, encoding="utf-8") as handle:
                state = json.load(handle)
            if state.get("version") != 1 or time.time() - state["saved"] > max_age:
                return
            systems = [(name, list(ids)) for name, ids in state["systems"]]
            metrics = {i: (when, monitor) for i, (when, monitor) in state["metrics"].items()}
            items, bad_since = dict(state["items"]), dict(state.get("badSince") or {})
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return
        with self.lock:
            self.systems, self.items, self.metrics = systems, items, metrics
            self.bad_since, self.status_time = bad_since, state.get("statusTime")
            self.restored = set(metrics)
        print(f"Keadaan terakhir dimuat: {len(items)} monitor, {len(metrics)} metrik", flush=True)

    def save_state(self, force=False):
        now = time.time()
        if not force and now - self.state_saved < self.state_every:
            return
        with self.lock:
            if not self.got_status:
                return
            text = json.dumps({"version": 1, "saved": now, "statusTime": self.status_time,
                               "systems": self.systems, "items": self.items, "badSince": self.bad_since,
                               "metrics": {i: [when, monitor] for i, (when, monitor) in self.metrics.items()}})
        self.state_saved = now
        try:
            with open(self.state_file + ".tmp", "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(self.state_file + ".tmp", self.state_file)
        except OSError as exc:
            print(f"Keadaan terakhir tidak tersimpan: {exc}", file=sys.stderr, flush=True)

    # -- status ----------------------------------------------------------
    def refresh_status(self):
        systems, items = [], {}
        for system in self.config["systems"]:
            visited, ids = set(), []
            for group_id in system["groupIds"]:
                found = group_monitors(self.api, str(group_id), visited)
                if not found:
                    raise AppManError(f"Grup {group_id} ({system['name']}) tidak berisi monitor")
                for item in found:
                    resource_id = str(item["RESOURCEID"])
                    ids.append(resource_id)
                    items[resource_id] = item
            systems.append((system["name"], list(dict.fromkeys(ids))))
        now = time.time()
        with self.lock:
            first, self.got_status = not self.got_status, True
            self.systems, self.items = systems, items
            self.status_time, self.error = now, None
            # Sejak kapan tiap monitor tidak normal (down, critical, atau warning); dihapus begitu normal lagi.
            bad = {i for i, item in items.items()
                   if str(item.get("AVAILABILITYSTATUS", "")).strip().lower() == "down"
                   or str(item.get("HEALTHSTATUS", "")).strip().lower() in ("critical", "warning")}
            self.bad_since = {i: self.bad_since.get(i, now) for i in bad}
        if first:
            print(f"Status {len(items)} monitor diterima, mengambil metrik...", flush=True)
            self.log_coverage(systems, items)
        self.write_members(systems, items)

    def log_coverage(self, systems, items):
        """Sekali saat start: monitor mana yang diambil metriknya, mana yang dilewati dan tipenya."""
        print(f"Pola tipe server: {self.config['serverTypePattern']}", flush=True)
        print(f"Tipe untuk disk: {', '.join(self.config.get('diskMonitorTypes', []))}", flush=True)
        for name, ids in systems:
            taken = [i for i in ids if self.server_type.search(str(items[i].get("TYPE", "")).strip())]
            print(f"  {name}: {len(ids)} monitor, {len(taken)} diambil metriknya", flush=True)
            skipped = {}
            for i in ids:
                if i not in taken:
                    skipped.setdefault(str(items[i].get("TYPE", "")).strip() or "(kosong)", []).append(
                        str(items[i].get("DISPLAYNAME", i)))
            for kind, names in sorted(skipped.items()):
                shown = ", ".join(names[:6]) + (f", +{len(names) - 6} lagi" if len(names) > 6 else "")
                print(f"    dilewati, tipe {kind} ({len(names)}): {shown}", flush=True)

    def write_members(self, systems, items):
        """Daftar server tiap sistem, dipakai make_export.py untuk mengambil riwayat dari database."""
        members = {name: [i for i in ids if self.server_type.search(str(items[i].get("TYPE", "")).strip())]
                   for name, ids in systems}
        text = json.dumps(members, indent=1)
        if text == self.members_text:
            return
        try:
            with open(self.members_file + ".tmp", "w", encoding="utf-8") as handle:
                handle.write(text)
            os.replace(self.members_file + ".tmp", self.members_file)
            self.members_text = text
        except OSError as exc:
            print(f"Daftar server tidak tersimpan: {exc}", file=sys.stderr, flush=True)

    def status_loop(self):
        while True:
            try:
                self.refresh_status()
                self.record_history()
                self.save_state()
                self.warehouse.import_folder(self.import_folder)
            except AppManError as exc:
                self.fail(self._scrub(exc))
            except Exception as exc:  # thread harus tetap hidup
                self.fail(f"Kesalahan internal: {type(exc).__name__}: {self._scrub(exc)}")
            time.sleep(self.status_every if self.items else 10)

    def _scrub(self, message):
        return _scrub_secret(message, getattr(self.api, "api_key", ""))

    def fail(self, message):
        safe = self._scrub(message)
        with self.lock:
            self.error = safe
        print(f"Gagal: {safe}", file=sys.stderr, flush=True)

    # -- metrik ----------------------------------------------------------
    def metric_ids(self):
        """Hanya server yang punya CPU, memori, atau disk."""
        return [i for i, item in self.items.items()
                if self.server_type.search(str(item.get("TYPE", "")).strip())]

    def is_unmanaged(self, resource_id):
        """Dipanggil dengan lock terpegang."""
        if not self.exclude_unmanaged:
            return False
        if str(self.items.get(resource_id, {}).get("MANAGED", "")).strip().lower() == "false":
            return True
        cached = self.metrics.get(resource_id)
        return bool(cached and not cached[1]["managed"])

    def next_due(self):
        now = time.time()
        with self.lock:
            due = [i for i in self.metric_ids()
                   if i not in self.in_flight
                   and now - self.attempted.get(i, 0) >= (self.empty_refresh if self.is_unmanaged(i) else self.refresh)]
            if not due:
                return None
            chosen = min(due, key=lambda i: self.attempted.get(i, 0))
            self.in_flight.add(chosen)
            return chosen

    def fetch_metric(self, resource_id):
        started = time.time()
        try:
            result = self.api.get("GetMonitorData", resourceid=resource_id)
            monitor = parse_monitor(result[0])
            now = time.time()
            with self.lock:
                previous = self.metrics.get(resource_id)
                old_values = previous[1] if previous else None
                seen, carried = {}, []
                for key in ATTRIBUTES:
                    if monitor[key] is not None:
                        seen[key] = now
                    elif (old_values and monitor["availability"] != "down" and old_values.get(key) is not None
                          and now - old_values["seen"].get(key, 0) <= self.metric_ttl):
                        carried.append(key)
            # Log memuat apa yang diterima kali ini, sebelum nilai terakhir dipakai pengganti.
            self.log_call(monitor, now - started, describe_empty(result[0], monitor), carried)
            with self.lock:
                for key in carried:
                    monitor[key] = old_values[key]
                    seen[key] = old_values["seen"][key]
                monitor["seen"] = seen
                self.metrics[resource_id] = (max(seen.values()) if seen else now, monitor)
                self.restored.discard(resource_id)
                self.failed.discard(resource_id)
        except Exception as exc:
            name = self.items.get(resource_id, {}).get("DISPLAYNAME", resource_id)
            with self.lock:
                self.failed.add(resource_id)
            took = time.time() - started
            print(f"{time.strftime('%H:%M:%S')}  GAGAL {name} [{self.items.get(resource_id, {}).get('TYPE', '?')}] "
                  f"{took:.1f}s: {self._scrub(exc)}", file=sys.stderr, flush=True)
        finally:
            with self.lock:
                self.in_flight.discard(resource_id)
                self.attempted[resource_id] = time.time()
                self.cycle.append(time.time() - started)
                total = len(self.metric_ids())
                if total and len(self.cycle) >= total:
                    took = sorted(self.cycle)
                    self.cycle = []
                    unmanaged = [m[1]["name"] for i, m in self.metrics.items() if self.is_unmanaged(i)]
                    empty = [m[1]["name"] for i, m in self.metrics.items()
                             if not self.is_unmanaged(i) and m[1]["availability"] != "down"
                             and all(m[1][k] is None for k in ATTRIBUTES)]
                    print(f"{time.strftime('%H:%M:%S')}  == siklus: {total} server. Per panggilan: tengah "
                          f"{took[len(took) // 2]:.1f}s, terlama {took[-1]:.1f}s, "
                          f"gagal {len(self.failed)}, unmanaged (dikeluarkan) {len(unmanaged)}, "
                          f"managed tanpa metrik {len(empty)}"
                          + (f" ({', '.join(empty[:5])}{', ...' if len(empty) > 5 else ''})" if empty else ""),
                          flush=True)

    def log_call(self, monitor, seconds, detail="", carried=()):
        """Satu baris per panggilan: jam, nama, tipe, lama, dan nilai yang terbaca."""
        slow = seconds >= self.config.get("slowSeconds", 20)
        if not (self.config.get("logEachCall", True) or slow or monitor["availability"] == "down"):
            return
        if monitor["availability"] == "down":
            note = "DOWN, metrik diabaikan"
        else:
            note = " ".join(f"{k}={monitor[k]:g}" if monitor[k] is not None else f"{k}=-" for k in ATTRIBUTES)
            missing = [k for k in ATTRIBUTES if monitor[k] is None]
            if len(missing) == len(ATTRIBUTES):
                note += "  <- tidak ada satu pun atribut terbaca"
            if carried:
                note += f"  -> nilai terakhir yang berhasil dipakai: {', '.join(carried)}"
        flag = "  LAMBAT" if slow else ""
        print(f"{time.strftime('%H:%M:%S')}  {monitor['name']} [{monitor['type']}] "
              f"{seconds:.1f}s  {note}{flag}", flush=True)
        if detail:
            print(f"           {detail}", flush=True)

    def metric_loop(self):
        while True:
            resource_id = self.next_due()
            if resource_id is None:
                time.sleep(0.5)
            else:
                self.fetch_metric(resource_id)

    def start(self):
        self.started_at = time.time()
        threading.Thread(target=self.status_loop, daemon=True).start()
        for _ in range(self.workers):
            threading.Thread(target=self.metric_loop, daemon=True).start()

    # -- gabungan --------------------------------------------------------
    def merged(self):
        """Dipanggil dengan lock terpegang."""
        # Umur nilai diukur dari pengambilan berhasil yang terakhir, bukan dari jam sekarang: bila AppMan
        # berhenti menjawab, layar tetap menampilkan nilai terakhir (diredupkan) alih-alih kosong.
        now = max((m[0] for i, m in self.metrics.items() if i not in self.restored), default=time.time())
        clock = time.time()
        systems = []
        for name, ids in self.systems:
            monitors = []
            for resource_id in ids:
                monitor = parse_monitor(self.items[resource_id])
                if self.only_servers and not self.server_type.search(monitor["type"]):
                    continue
                if self.is_unmanaged(resource_id):
                    continue
                since = self.bad_since.get(resource_id)
                if since is not None and clock - since < self.alarm_delay:
                    # Belum bertahan cukup lama: kemungkinan alarm sesaat, jadi belum ditampilkan.
                    monitor["availability"] = "up"
                    monitor["health"] = "warning" if self.alarm_pending_as == "warning" else "clear"
                cached = self.metrics.get(resource_id)
                if cached and monitor["availability"] != "down":
                    # Nilai dari sebelum restart tetap tampil sampai server itu selesai diambil ulang.
                    restored = resource_id in self.restored
                    for key in ATTRIBUTES:
                        if (restored and key in cached[1]["seen"]) or now - cached[1]["seen"].get(key, 0) <= self.metric_ttl:
                            monitor[key] = cached[1][key]
                monitors.append(monitor)
            systems.append((name, monitors))
        return systems

    def coverage(self):
        """(server dengan metrik segar, total server). Dipanggil dengan lock terpegang."""
        now = time.time()
        ids = self.metric_ids()
        fresh = sum(i in self.metrics and i not in self.restored and now - self.metrics[i][0] <= self.metric_ttl
                    for i in ids)
        return fresh, len(ids)

    def waiting_for_disks(self):
        """Server disk yang belum selesai dibaca sejak start, per sistem. Dipanggil dengan lock terpegang.

        Yang ditunggu: server bertipe disk yang managed dan tidak down. Server yang sudah dicoba tetapi gagal
        atau tidak punya nilai disk dianggap selesai, supaya tidak menahan selamanya.
        """
        prefixes = tuple(t.lower() for t in self.config["diskMonitorTypes"])
        waiting = {}
        for name, ids in self.systems:
            for i in ids:
                item = self.items.get(i, {})
                kind = str(item.get("TYPE", "")).strip()
                if (not self.server_type.search(kind) or not kind.lower().startswith(prefixes)
                        or self.is_unmanaged(i)
                        or str(item.get("AVAILABILITYSTATUS", "")).strip().lower() == "down"):
                    continue
                if self.attempted.get(i, 0) < self.started_at:
                    waiting[name] = waiting.get(name, 0) + 1
        return waiting

    def record_history(self):
        now = int(time.time() * 1000)
        with self.lock:
            if not self.warm:
                waiting = self.waiting_for_disks() if self.items else {"(status)": 1}
                if waiting and time.time() - self.started_at < self.warmup_limit:
                    return
                self.warm = True
                note = "" if not waiting else " (batas tunggu habis; belum terbaca: " + \
                    ", ".join(f"{k} {v}" for k, v in waiting.items()) + ")"
                print(f"{time.strftime('%H:%M:%S')}  Semua disk sudah terbaca, riwayat Langsung dilanjutkan{note}", flush=True)
            fresh, total = self.coverage()
            if not total or fresh < total * HISTORY_MIN_COVERAGE:
                return
            if self.history and now - self.history[-1]["t"] < self.refresh * 1000 - 500:
                return
            cards = build_snapshot(self.config, self.merged())["systems"]
            def top(card, key):
                return card[key + "Max"]["value"] if card.get(key + "Max") else None
            point = {"t": now, "systems": {c["name"]: {
                "cpu": c["cpuAvg"], "mem": c["memAvg"], "disk": c.get("diskAvg"),
                "cpuMax": top(c, "cpu"), "memMax": top(c, "mem"), "diskMax": top(c, "disk")} for c in cards},
                # Disk per server, untuk pertumbuhan per server di mode Langsung (tidak dikirim ke layar).
                "disk": self.disk_per_server()}
            self.history = [p for p in self.history + [point] if now - p["t"] <= self.history_ms]
            history = list(self.history)
        try:
            os.makedirs(os.path.dirname(self.history_file) or ".", exist_ok=True)
            with open(self.history_file + ".tmp", "w", encoding="utf-8") as handle:
                json.dump(history, handle)
            os.replace(self.history_file + ".tmp", self.history_file)
        except OSError as exc:
            print(f"Riwayat tidak tersimpan: {exc}", file=sys.stderr, flush=True)

    def disk_per_server(self):
        """{id: disk %} untuk server bertipe disk yang nilai disknya segar. Dipanggil dengan lock terpegang."""
        prefixes = tuple(t.lower() for t in self.config["diskMonitorTypes"])
        now, values = time.time(), {}
        for resource_id, (_, monitor) in self.metrics.items():
            seen = monitor.get("seen", {}).get("disk", 0)
            if (monitor["disk"] is not None and now - seen <= self.metric_ttl and not self.is_unmanaged(resource_id)
                    and resource_id not in self.restored
                    and monitor["type"].lower().startswith(prefixes)):
                values[resource_id] = round(monitor["disk"], 2)
        return values

    def live_disk_level(self):
        """Disk rata-rata (%) per sistem di mode Langsung, dari kumpulan server yang tetap.

        Kumpulan server: yang ada di titik pertama jendela dengan disk di atas batas bawah dan di bawah batas atas.
        Nilai tiap titik = rata-rata awal kumpulan itu + rata-rata perubahan server yang terbaca di titik tersebut,
        jadi server yang belum terbaca (misalnya sesaat setelah restart) atau baru ditambahkan tidak membuat lompatan.
        Tertinggi = disk tertinggi di antara server kumpulan itu. Dipanggil dengan lock terpegang.
        """
        points = [p for p in self.history if p.get("disk")]
        if not points:
            return None
        # Titik lama tanpa data per server (dari versi sebelumnya) tetap ditampilkan dengan rata-rata biasa,
        # sampai tergeser keluar dari jendela 8 jam.
        older = [p for p in self.history if not p.get("disk") and p["t"] < points[0]["t"]]
        low, high = self.config["diskAboveExclusive"], self.config["diskBelowExclusive"]
        base = {i: v for i, v in points[0]["disk"].items() if low < v < high}
        series = {}
        for name, ids in self.systems:
            kept = [i for i in ids if i in base]
            line = [[p["t"], p["systems"][name]["disk"], p["systems"][name].get("diskMax") or p["systems"][name]["disk"]]
                    for p in older if p["systems"].get(name, {}).get("disk") is not None]
            if kept:
                start = sum(base[i] for i in kept) / len(kept)
                for p in points:
                    present = [i for i in kept if i in p["disk"]]
                    if present:
                        change = sum(p["disk"][i] - base[i] for i in present) / len(present)
                        line.append([p["t"], round(start + change, 2), round(max(p["disk"][i] for i in present), 2)])
            series[name] = line
        return series

    def payload(self, banner, since=None):
        """since: waktu titik riwayat terakhir yang sudah dimiliki layar. Bila masih sama,
        riwayat tidak dikirim ulang (riwayat adalah bagian terbesar dan hanya bertambah tiap menit)."""
        archive = self.warehouse.info()
        with self.lock:
            now = time.time()
            data = build_snapshot(self.config, self.merged()) if self.items else None
            fresh, total = self.coverage()
            attempted = sum(i in self.attempted for i in self.metric_ids())
            stale = self.status_time is None or now - self.status_time > max(
                self.status_every * 3, 120)
            last = self.history[-1]["t"] if self.history else 0
            body = {
                "thresholds": self.config.get("thresholds"),
                "updated": int(self.status_time * 1000) if self.status_time else None,
                "stale": stale,
                "error": self.error,
                "banner": banner,
                "metrics": {"fresh": fresh, "total": total, "loading": attempted < total},
                "data": data,
                "historyLast": last,
                "archive": archive,
            }
            if since != last:
                body["history"] = [{"t": p["t"], "systems": p["systems"]} for p in self.history]
                body["liveDiskLevel"] = self.live_disk_level()
            return body

    def trend(self, start, end, cstart=None, cend=None):
        names = [s["name"] for s in self.config["systems"]]
        main = self.warehouse.query(start, end, names)
        span_limit = 8 * 24 * 3600 * 1000
        compare_within = cstart is None or cend is None or cend - cstart <= span_limit
        level = "h" if end - start <= span_limit and compare_within else "d"
        compare = self.warehouse.query(cstart, cend, names, level) if cstart is not None else None
        return {"from": start, "to": end, "granularity": main["granularity"], "series": main["series"],
                "compare": None if compare is None else {"from": cstart, "to": cend, **compare}}


ASSET_TYPES = {"woff2": "font/woff2", "png": "image/png", "svg": "image/svg+xml"}
# Nama berkas aset memuat hash isinya, jadi boleh disimpan browser selamanya.
ASSET_CACHE = "public, max-age=31536000, immutable"
ASSET_NAME = re.compile(r"^[a-z0-9-]+\.[0-9a-f]{10}\.(woff2|png|svg)$")


def asset_path(name, folder=None):
    """Path berkas aset bila namanya sah dan berkasnya ada, selain itu None."""
    if not ASSET_NAME.match(name):
        return None
    path = os.path.join(folder or os.path.join(BASE_DIR, "assets"), name)
    return path if os.path.isfile(path) else None


def make_handler(collector, banner):
    class Handler(BaseHTTPRequestHandler):
        def send(self, status, content_type, body, cache="no-store"):
            if len(body) > 1024 and "gzip" in self.headers.get("Accept-Encoding", ""):
                body = gzip.compress(body, 5)
                self.send_response(status)
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            else:
                self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def trend(self, query):
            def number(name, required=True):
                raw = query.get(name, [""])[0]
                if not raw and not required:
                    return None
                value = int(raw)
                if not 0 < value < 4102444800000:   # sebelum tahun 2100
                    raise ValueError
                return value
            try:
                start, end = number("from"), number("to")
                cstart, cend = number("cfrom", False), number("cto", False)
                if end < start or end - start > 6 * 366 * 86400000 or (cstart is None) != (cend is None):
                    raise ValueError
                if cstart is not None and cend < cstart:
                    raise ValueError
            except (ValueError, KeyError):
                return self.send(400, "application/json", b'{"error":"parameter tidak valid"}')
            self.send(200, "application/json", json.dumps(collector.trend(start, end, cstart, cend)).encode())

        def do_GET(self):
            path, _, query = self.path.partition("?")
            query = urllib.parse.parse_qs(query)
            if path in ("/", "/index.html"):
                with open(os.path.join(BASE_DIR, "index.html"), "rb") as handle:
                    self.send(200, "text/html; charset=utf-8", handle.read(), "no-cache")
            elif path.startswith("/assets/") and asset_path(path[8:]):
                with open(asset_path(path[8:]), "rb") as handle:
                    self.send(200, ASSET_TYPES[path.rsplit(".", 1)[1]], handle.read(), ASSET_CACHE)
            elif path == "/api/data":
                try:
                    since = int(query.get("since", [""])[0])
                except ValueError:
                    since = None
                self.send(200, "application/json", json.dumps(collector.payload(banner, since)).encode())
            elif path == "/api/trend":
                self.trend(query)
            elif path == "/healthz":
                self.send(200, "text/plain", b"ok")
            else:
                self.send(404, "text/plain", b"not found")

        def log_message(self, *args):
            pass

    return Handler


def main():
    # Diimpor di sini supaya modul ini juga bisa dipakai tanpa warehouse SQLite (misalnya di Snoomp).
    from warehouse import Warehouse
    api_key = os.environ.get("APPMAN_APIKEY", "").strip()
    if not api_key:
        sys.exit("Set environment variable APPMAN_APIKEY terlebih dahulu.")
    with open(os.environ.get("CONFIG_FILE", os.path.join(BASE_DIR, "config.json")),
              encoding="utf-8") as handle:
        config = json.load(handle)
    api = AppMan((os.environ.get("APPMAN_URL", "").strip() or config["appmanUrl"]), api_key,
                 config.get("timeoutSeconds", 90), config.get("maxCallsPerMinute", 600))
    history_file = os.environ.get("HISTORY_FILE", os.path.join(BASE_DIR, "data", "history.json"))
    warehouse = Warehouse(os.environ.get(
        "WAREHOUSE_FILE", os.path.join(os.path.dirname(history_file), "warehouse.db")))
    collector = Collector(api, config, history_file, warehouse)
    collector.start()
    port = int(os.environ.get("PORT", "8080"))
    handler = make_handler(collector, os.environ.get("DASHBOARD_BANNER", ""))
    print(f"Dashboard: http://localhost:{port}/", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), handler).serve_forever()


if __name__ == "__main__":
    main()
