"""Menjalankan pengumpul data AppMan di proses API Snoomp."""
import json
import logging
import os
import threading

from app.database import engine
from app.coresystem.engine import AppMan, Collector
from app.coresystem.store import PgWarehouse

logger = logging.getLogger(__name__)

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("CORESYSTEM_DATA_DIR", "/app/data/coresystem")
INDEX_FILE = os.path.join(HERE, "static", "index.html")

_lock = threading.Lock()
_collector = None
_disabled_reason = "Pengumpul data belum berjalan"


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
        api = AppMan(os.environ.get("APPMAN_URL", config["appmanUrl"]), api_key,
                     config.get("timeoutSeconds", 90), config.get("maxCallsPerMinute", 600))
        collector = Collector(api, config, os.path.join(DATA_DIR, "history.json"), PgWarehouse(engine))
        collector.start()
    except Exception as exc:  # noqa: BLE001 — dashboard tambahan tidak boleh menjatuhkan Snoomp
        _disabled_reason = f"Gagal start: {type(exc).__name__}: {exc}"
        logger.exception("Core System dashboard gagal start")
        return
    with _lock:
        _collector = collector
    logger.info("Core System dashboard aktif di /dashboard/coresystem/ (data di %s)", DATA_DIR)


def payload():
    if _collector is None:
        return {"updated": None, "stale": False, "error": _disabled_reason, "banner": "",
                "metrics": {"fresh": 0, "total": 0, "loading": False}, "data": None, "history": [], "archive": None}
    return _collector.payload(os.environ.get("CORESYSTEM_BANNER", ""))


def trend(start, end, cstart=None, cend=None):
    if _collector is None:
        return None
    return _collector.trend(start, end, cstart, cend)
