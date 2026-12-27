"""Menjalankan pengumpul data AppMan di proses API Snoomp."""
import json
import logging
import os
import threading
import time
import urllib.parse

from app.database import engine
from app.coresystem.engine import AppMan, Collector
from app.coresystem.store import PgWarehouse

logger = logging.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("CORESYSTEM_DATA_DIR", "/app/data/coresystem")
INDEX_FILE = os.path.join(HERE, "static", "index.html")
ASSETS_DIR = os.path.join(HERE, "static", "assets")

_lock = threading.Lock()
_cache_lock = threading.Lock()
_payload_cache = {}
_trend_cache = {}
_PAYLOAD_CACHE_TTL = 5.0
_TREND_CACHE_TTL = 15.0
_CACHE_MAX_ENTRIES = 64
_collector = None
_store = None
_disabled_reason = "Pengumpul data belum berjalan"


def _cache_get(cache, key, ttl):
    with _cache_lock:
        entry = cache.get(key)
        if entry is not None and time.monotonic() - entry[0] < ttl:
            return entry[1]
    return None


def _cache_set(cache, key, value, ttl):
    now = time.monotonic()
    with _cache_lock:
        if key not in cache and len(cache) >= _CACHE_MAX_ENTRIES:
            for k in [k for k, (ts, _) in cache.items() if now - ts >= ttl]:
                cache.pop(k, None)
            if len(cache) >= _CACHE_MAX_ENTRIES:
                cache.pop(next(iter(cache)), None)
        cache[key] = (now, value)


def _load_config():
    """config.json di folder data (bisa diubah tanpa membangun ulang image) menang atas bawaan."""
    for path in (os.path.join(DATA_DIR, "config.json"), os.path.join(HERE, "config.default.json")):
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                logger.info("Core System: konfigurasi dari %s", path)
                return json.load(handle)
    raise FileNotFoundError("config.default.json tidak ada")


def start():
    """Dipanggil sekali saat aplikasi start. Tidak pernah membuat Snoomp gagal start."""
    global _collector, _disabled_reason
    api_key = os.environ.get("APPMAN_APIKEY", "").strip()
    if not api_key:
        _disabled_reason = "APPMAN_APIKEY belum diisi di .env Snoomp"
        logger.warning("Core System dashboard nonaktif: %s", _disabled_reason)
        return
    try:
        config = _load_config()
        os.makedirs(os.path.join(DATA_DIR, "import"), exist_ok=True)
        appman_url = os.environ.get("APPMAN_URL", "").strip() or config["appmanUrl"]
        parsed_url = urllib.parse.urlparse(appman_url)
        if (parsed_url.scheme.lower() == "http"
                and (parsed_url.hostname or "").lower() not in ("localhost", "127.0.0.1", "::1")):
            logger.warning("Core System: APPMAN_URL uses plain HTTP; AppMan API key is sent without TLS")
        api = AppMan(appman_url, api_key,
                     config.get("timeoutSeconds", 90), config.get("maxCallsPerMinute", 600))
        store = PgWarehouse(engine)
        collector = Collector(api, config, os.path.join(DATA_DIR, "history.json"), store)
        collector.start()
        if config.get("recordHistory", True):
            threading.Thread(target=_record_loop, args=(collector, store, config), daemon=True,
                             name="coresystem-record").start()
    except Exception:  # noqa: BLE001 — dashboard tambahan tidak boleh menjatuhkan Snoomp
        # Keep raw exception details out of the public /api/data error field.
        _disabled_reason = "Pengumpul data gagal start; periksa log server"
        logger.exception("Core System dashboard gagal start")
        return
    with _lock:
        _collector = collector
    with _cache_lock:
        _payload_cache.clear()
        _trend_cache.clear()
    logger.info("Core System dashboard aktif di /dashboard/coresystem/ (data di %s)", DATA_DIR)


def payload(since=None):
    collector = _collector
    if collector is None:
        return {"updated": None, "stale": False, "error": _disabled_reason, "banner": "",
                "metrics": {"fresh": 0, "total": 0, "loading": False}, "data": None, "history": [],
                "historyLast": 0, "archive": None}
    banner = os.environ.get("CORESYSTEM_BANNER", "")
    key = (id(collector), since, banner)
    cached = _cache_get(_payload_cache, key, _PAYLOAD_CACHE_TTL)
    if cached is not None:
        return cached
    result = collector.payload(banner, since)
    _cache_set(_payload_cache, key, result, _PAYLOAD_CACHE_TTL)
    return result


def trend(start, end, cstart=None, cend=None):
    collector = _collector
    if collector is None:
        return None
    key = (id(collector), start, end, cstart, cend)
    cached = _cache_get(_trend_cache, key, _TREND_CACHE_TTL)
    if cached is not None:
        return cached
    result = collector.trend(start, end, cstart, cend)
    try:
        names = [s["name"] for s in collector.config["systems"]]
        level = result["granularity"]["disk"]
        store = collector.warehouse
        main = store.disk_level(start, end, names, level)
        if level == "h" and not any(main.values()):
            # Disk per jam hanya 30 hari; bila periodenya lebih lama, pakai data harian.
            level = result["granularity"]["disk"] = "d"
            main = store.disk_level(start, end, names, level)
        compare = store.disk_level(cstart, cend, names, level) if cstart is not None else None
        if compare is not None and level == "h" and not any(compare.values()):
            # Pembanding lebih lama dari 30 hari: keduanya memakai data harian supaya bisa ditumpuk.
            level = result["granularity"]["disk"] = "d"
            main = store.disk_level(start, end, names, level)
            compare = store.disk_level(cstart, cend, names, level)
        result["diskLevel"] = {"series": main, "compare": compare}
    except Exception as exc:  # noqa: BLE001 — tanpa ini halaman memakai rata-rata biasa
        logger.warning("Core System: disk per server gagal: %s: %s", type(exc).__name__, exc)
    _cache_set(_trend_cache, key, result, _TREND_CACHE_TTL)
    return result


def live_samples(collector, config, last_seen):
    """Nilai yang baru masuk sejak pencatatan sebelumnya, dari server yang managed dan tidak down.

    Nilai pengganti (nilai lama yang dipakai saat AppMan memberi data kosong) tidak dicatat ulang,
    karena waktunya tidak berubah. Disk hanya dari tipe yang ada di diskMonitorTypes.
    """
    disk_prefixes = tuple(t.lower() for t in config.get("diskMonitorTypes", []))
    samples, seen_now = [], {}
    with collector.lock:
        members = [(int(i), name) for name, ids in collector.systems for i in ids
                   if collector.server_type.search(str(collector.items.get(i, {}).get("TYPE", "")).strip())
                   and not collector.is_unmanaged(i)]
        for resource_id, (_, monitor) in collector.metrics.items():
            # Nilai dari state.json (sebelum restart) sudah dicatat sebelumnya.
            if (monitor["availability"] == "down" or collector.is_unmanaged(resource_id)
                    or resource_id in collector.restored):
                continue
            for key in ("cpu", "mem", "disk"):
                when = monitor.get("seen", {}).get(key)
                if monitor[key] is None or when is None or when <= last_seen.get((resource_id, key), 0):
                    continue
                if key == "disk" and not monitor["type"].lower().startswith(disk_prefixes):
                    continue
                samples.append((int(resource_id), key, float(monitor[key]), when))
                seen_now[(resource_id, key)] = when
    return samples, members, seen_now


def _record_loop(collector, store, config):
    """Tiap menit: tambahkan nilai baru ke riwayat per jam dan per hari di database."""
    every = config.get("recordSeconds", 60)
    last_seen = {}
    while True:
        time.sleep(every)
        try:
            samples, members, seen_now = live_samples(collector, config, last_seen)
            if samples:
                store.record_live(samples, members)
                last_seen.update(seen_now)
        except Exception as exc:  # noqa: BLE001 — dicoba lagi menit berikutnya
            logger.warning("Core System: pencatatan riwayat gagal: %s: %s", type(exc).__name__, exc)


def status_now():
    """Status of each Core System for other pages, in the words of AppMan. Empty when it is not set up."""
    body = payload(since=0)
    data = body.get("data")
    if not data:
        return []

    def state(card):
        if body.get("stale") or not card["total"]:
            return "unknown"
        if card["down"] or card["critical"]:
            return "critical"
        return "warning" if card["warning"] or card["unknown"] else "normal"

    return [{"name": card["name"], "state": state(card)} for card in data["systems"]]
