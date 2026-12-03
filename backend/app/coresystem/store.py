"""Riwayat jangka panjang dashboard Core System di PostgreSQL Snoomp (skema coresystem).

Antarmukanya sama dengan Warehouse SQLite di proyek dashboard mandiri (import_folder, info, query),
jadi Collector di engine.py bisa memakainya tanpa perubahan.

CSV yang diterima, dikenali dari kepalanya:
- per server (make_export.py --per-server): level,system,resid,metric,ts,total,samples,min,max
- ringkasan per sistem (make_export.py biasa): level,system,metric,ts,avg,min,max,servers
"""
import csv
import glob
import logging
import os
import threading
import time

from sqlalchemy import text

from app.coresystem.schema import SCHEMA_SQL

logger = logging.getLogger(__name__)

METRICS = ("cpu", "mem", "disk")
HOUR_MS = 3600 * 1000
HOURLY_MAX_SPAN = 8 * 24 * HOUR_MS   # rentang lebih panjang dari ini ditampilkan per hari
SERVER_COLUMNS = ("level", "system", "resid", "metric", "ts", "total", "samples", "min", "max")
SYSTEM_COLUMNS = ("level", "system", "metric", "ts", "avg", "min", "max", "servers")


class PgWarehouse:
    def __init__(self, engine):
        self.engine = engine
        self.lock = threading.Lock()
        self.cached_info = (0.0, None)
        raw = engine.raw_connection()
        try:
            with raw.cursor() as cursor:
                cursor.execute(SCHEMA_SQL)
            raw.commit()
        finally:
            raw.close()

    # -- impor -----------------------------------------------------------
    def import_folder(self, folder):
        """Impor semua *.csv di folder, lalu ganti namanya menjadi *.csv.selesai atau *.csv.gagal."""
        for path in sorted(glob.glob(os.path.join(folder, "*.csv"))):
            name = os.path.basename(path)
            try:
                kind, rows = self.import_csv(path)
                os.replace(path, path + ".selesai")
                logger.info("Core System: %s diimpor (%s), %d baris", name, kind, rows)
            except Exception as exc:  # noqa: BLE001 — satu berkas rusak tidak boleh menghentikan impor lain
                try:
                    os.replace(path, path + ".gagal")
                except OSError:
                    pass
                logger.warning("Core System: %s gagal diimpor: %s: %s", name, type(exc).__name__, exc)

    def import_csv(self, path):
        with open(path, newline="", encoding="utf-8-sig") as handle:
            header = [c.strip() for c in next(csv.reader(handle), [])]
        # Nama kolom dipakai di SQL tabel sementara, jadi hanya huruf kecil dan garis bawah.
        if not header or any(not c.replace("_", "").isalpha() or not c.islower() for c in header):
            raise ValueError("kepala CSV tidak valid")
        if set(SERVER_COLUMNS) <= set(header):
            kind, rows = "per server", self._load(path, header, SERVER_COLUMNS, self._merge_server)
        elif set(SYSTEM_COLUMNS) <= set(header):
            kind, rows = "ringkasan sistem", self._load(path, header, SYSTEM_COLUMNS, self._merge_system)
        else:
            raise ValueError("kolom CSV tidak dikenali: " + ", ".join(header))
        self.cached_info = (0.0, None)
        return kind, rows

    def _load(self, path, header, columns, merge):
        """COPY CSV ke tabel sementara lalu gabungkan, semuanya dalam satu transaksi."""
        stage_columns = ", ".join(f"{c} text" for c in header)
        with self.lock:
            raw = self.engine.raw_connection()
            try:
                with raw.cursor() as cursor, open(path, encoding="utf-8-sig") as handle:
                    cursor.execute(f"CREATE TEMP TABLE stage ({stage_columns}) ON COMMIT DROP")
                    cursor.copy_expert("COPY stage FROM STDIN WITH (FORMAT csv, HEADER true)", handle)
                    rows = merge(cursor, os.path.basename(path))
                raw.commit()
                return rows
            except Exception:
                raw.rollback()
                raise
            finally:
                raw.close()

    @staticmethod
    def _merge_server(cursor, source):
        cursor.execute("""
            CREATE TEMP TABLE clean ON COMMIT DROP AS
            SELECT trim(level) AS level, trim(system) AS system, resid::bigint AS resid, trim(metric) AS metric,
                   to_timestamp(ts::bigint / 1000.0) AS ts, total::double precision AS total,
                   samples::double precision::bigint AS samples,
                   nullif(trim(min), '')::double precision AS min, nullif(trim(max), '')::double precision AS max
            FROM stage
            WHERE trim(level) IN ('h', 'd') AND trim(metric) IN ('cpu', 'mem', 'disk')""")
        cursor.execute("SELECT count(*), min(ts), max(ts) FROM clean")
        rows, low, high = cursor.fetchone()
        if not rows:
            return 0
        cursor.execute("INSERT INTO coresystem.dim_system SELECT DISTINCT system FROM clean ON CONFLICT DO NOTHING")
        cursor.execute("""
            INSERT INTO coresystem.server_system (resid, system, first_seen, last_seen)
            SELECT resid, system, min(ts), max(ts) FROM clean GROUP BY 1, 2
            ON CONFLICT (resid, system) DO UPDATE
              SET first_seen = least(coresystem.server_system.first_seen, excluded.first_seen),
                  last_seen = greatest(coresystem.server_system.last_seen, excluded.last_seen)""")
        cursor.execute("SELECT coresystem.ensure_partitions(%s::date, (%s + interval '1 month')::date)", (low, high))
        # Arsip AppMan lebih lengkap daripada catatan langsung Snoomp, jadi catatan langsung di rentang ini diganti.
        cursor.execute("""
            DELETE FROM coresystem.fact_server f USING
              (SELECT level, min(ts) AS low, max(ts) AS high FROM clean GROUP BY level) r
            WHERE f.src = 'l' AND f.level = r.level
              AND f.ts >= r.low - CASE r.level WHEN 'h' THEN interval '1 hour' ELSE interval '1 day' END
              AND f.ts <= r.high + CASE r.level WHEN 'h' THEN interval '1 hour' ELSE interval '1 day' END""")
        # Satu server di dua sistem muncul dua kali di CSV; nilainya sama, jadi cukup satu.
        cursor.execute("""
            INSERT INTO coresystem.fact_server (level, metric, resid, ts, total, samples, min, max)
            SELECT DISTINCT ON (level, metric, resid, ts) level, metric, resid, ts, total, samples, min, max
            FROM clean ORDER BY level, metric, resid, ts
            ON CONFLICT (level, metric, resid, ts) DO UPDATE
              SET total = excluded.total, samples = excluded.samples, min = excluded.min, max = excluded.max, src = 'a'""")
        cursor.execute("SELECT coresystem.refresh_fact_system(%s - interval '1 day', %s + interval '1 day')", (low, high))
        cursor.execute("INSERT INTO coresystem.load_log (source, kind, rows_in, ts_from, ts_to) VALUES (%s, 'server', %s, %s, %s)",
                       (source, rows, low, high))
        return rows

    @staticmethod
    def _merge_system(cursor, source):
        cursor.execute("""
            CREATE TEMP TABLE clean ON COMMIT DROP AS
            SELECT trim(level) AS level, trim(system) AS system, trim(metric) AS metric,
                   to_timestamp(ts::bigint / 1000.0) AS ts, avg::numeric AS avg,
                   nullif(trim(min), '')::double precision AS min, nullif(trim(max), '')::double precision AS max,
                   nullif(trim(servers), '')::double precision::integer AS servers
            FROM stage
            WHERE trim(level) IN ('h', 'd') AND trim(metric) IN ('cpu', 'mem', 'disk')
              AND avg::numeric BETWEEN 0 AND 100""")
        cursor.execute("SELECT count(*), min(ts), max(ts) FROM clean")
        rows, low, high = cursor.fetchone()
        if not rows:
            return 0
        cursor.execute("INSERT INTO coresystem.dim_system SELECT DISTINCT system FROM clean ON CONFLICT DO NOTHING")
        cursor.execute("""
            INSERT INTO coresystem.fact_system (level, system, metric, ts, avg, min, max, servers)
            SELECT level, system, metric, ts, avg, min, max, servers FROM clean
            ON CONFLICT (level, system, metric, ts) DO UPDATE
              SET avg = excluded.avg, min = excluded.min, max = excluded.max, servers = excluded.servers""")
        cursor.execute("INSERT INTO coresystem.load_log (source, kind, rows_in, ts_from, ts_to) VALUES (%s, 'sistem', %s, %s, %s)",
                       (source, rows, low, high))
        return rows

    # -- catatan dari data langsung -------------------------------------
    def record_live(self, samples, members):
        """Menambahkan sampel langsung ke baris per jam dan per hari (src 'l'), lalu menghitung ulang ringkasannya.

        samples: [(resid, metric, nilai, waktu epoch detik)]; members: [(resid, sistem)].
        Jam dan hari dihitung dalam WIB. Baris arsip AppMan ('a') pada jam atau hari yang sama tidak diubah.
        """
        if not samples:
            return 0
        from psycopg2.extras import execute_values
        with self.lock:
            raw = self.engine.raw_connection()
            try:
                with raw.cursor() as cursor:
                    cursor.execute("CREATE TEMP TABLE live (resid bigint, metric text, v double precision, t timestamptz) ON COMMIT DROP")
                    execute_values(cursor, "INSERT INTO live VALUES %s",
                                   samples, template="(%s, %s, %s, to_timestamp(%s))")
                    cursor.execute("CREATE TEMP TABLE member (resid bigint, system text) ON COMMIT DROP")
                    execute_values(cursor, "INSERT INTO member VALUES %s", members)
                    cursor.execute("INSERT INTO coresystem.dim_system SELECT DISTINCT system FROM member ON CONFLICT DO NOTHING")
                    cursor.execute("""
                        INSERT INTO coresystem.server_system (resid, system, first_seen, last_seen)
                        SELECT resid, system, now(), now() FROM member
                        ON CONFLICT (resid, system) DO UPDATE SET last_seen = now()""")
                    cursor.execute("SELECT min(t), max(t) FROM live")
                    low, high = cursor.fetchone()
                    cursor.execute("SELECT coresystem.ensure_partitions((%s - interval '1 day')::date, (%s + interval '1 month')::date)", (low, high))
                    cursor.execute("""
                        INSERT INTO coresystem.fact_server AS f (level, metric, resid, ts, total, samples, min, max, src)
                        SELECT level, metric, resid, bucket, sum(v), count(*), min(v), max(v), 'l' FROM (
                          SELECT 'h' AS level, metric, resid, date_trunc('hour', t) AS bucket, v FROM live
                          UNION ALL
                          SELECT 'd', metric, resid, date_trunc('day', t AT TIME ZONE 'Asia/Jakarta') AT TIME ZONE 'Asia/Jakarta', v FROM live
                        ) x GROUP BY 1, 2, 3, 4
                        ON CONFLICT (level, metric, resid, ts) DO UPDATE
                          SET total = f.total + excluded.total, samples = f.samples + excluded.samples,
                              min = least(f.min, excluded.min), max = greatest(f.max, excluded.max)
                          WHERE f.src = 'l'""")
                    day = "date_trunc('day', %s AT TIME ZONE 'Asia/Jakarta') AT TIME ZONE 'Asia/Jakarta'"
                    cursor.execute(f"SELECT coresystem.refresh_fact_system({day}, {day} + interval '1 day')", (low, high))
                raw.commit()
            except Exception:
                raw.rollback()
                raise
            finally:
                raw.close()
        self.cached_info = (0.0, None)
        return len(samples)

    # -- baca ------------------------------------------------------------
    def info(self):
        """Rentang waktu data yang tersedia (milidetik), di-cache 30 detik."""
        now = time.time()
        if now - self.cached_info[0] < 30:
            return self.cached_info[1]
        with self.engine.connect() as db:
            low, high = db.execute(text(
                "SELECT (extract(epoch FROM min(ts)) * 1000)::bigint, (extract(epoch FROM max(ts)) * 1000)::bigint "
                "FROM coresystem.fact_system")).one()
        value = {"from": low, "to": high} if low is not None else None
        self.cached_info = (now, value)
        return value

    def query(self, start, end, systems, level=None):
        """Seri per metrik dan sistem. level h = per jam, d = per hari, kosong = dipilih dari rentang.

        Metrik yang tidak punya data per jam (disk hanya menyimpan 30 hari) otomatis memakai data harian.
        """
        level = level or ("h" if end - start <= HOURLY_MAX_SPAN else "d")
        series, used = {}, {}
        sql = text("SELECT system, (extract(epoch FROM ts) * 1000)::bigint, avg::float8, max FROM coresystem.fact_system "
                   "WHERE level = :level AND metric = :metric "
                   "AND ts BETWEEN to_timestamp(:start / 1000.0) AND to_timestamp(:end / 1000.0) ORDER BY ts")
        with self.engine.connect() as db:
            for metric in METRICS:
                for attempt in ([level, "d"] if level == "h" else ["d"]):
                    rows = db.execute(sql, {"level": attempt, "metric": metric, "start": start, "end": end}).all()
                    if rows:
                        break
                used[metric] = attempt
                series[metric] = {name: [] for name in systems}
                for system, ts, avg, high in rows:
                    if system in series[metric]:
                        series[metric][system].append([ts, avg, high])
        return {"granularity": used, "series": series}

    def disk_growth(self, start, end, base_start, base_end, systems, level):
        """Pertumbuhan disk per server, dirata-rata per sistem (poin persen).

        Titik awal tiap server = nilai pertamanya di awal jendela [base_start, base_end] (dua langkah pertama,
        supaya satu titik yang bolong tidak membuang server). Server yang baru muncul sesudahnya tidak dihitung.
        Hanya server yang
        di titik awal itu di atas 0 dan di bawah 80% yang dihitung, dan kumpulan itu tetap sepanjang grafik,
        jadi server yang melewati 80% atau baru ditambahkan tidak membuat lompatan.
        Hasil: series {sistem: [[ts, rata-rata, tertinggi]]}, base {sistem: {avg, max, time, servers}}.
        """
        sql = text("""
            WITH srv AS (
              SELECT resid, ts, total / samples AS v FROM coresystem.fact_server
              WHERE level = :level AND metric = 'disk' AND samples > 0
                AND ts BETWEEN to_timestamp(least(:start, :bstart) / 1000.0) AND to_timestamp(:end / 1000.0)),
            base AS (
              SELECT DISTINCT ON (resid) resid, v AS bv, ts AS bts FROM srv
              WHERE ts BETWEEN to_timestamp(:bstart / 1000.0) AND to_timestamp(:bend / 1000.0)
              ORDER BY resid, ts),
            kept AS (SELECT * FROM base WHERE bv > 0 AND bv < 80)
            SELECT m.system, (extract(epoch FROM f.ts) * 1000)::bigint AS t,
                   round(avg(f.v - k.bv)::numeric, 2)::float8, round(max(f.v - k.bv)::numeric, 2)::float8,
                   round(avg(k.bv)::numeric, 2)::float8, round(max(k.bv)::numeric, 2)::float8,
                   (extract(epoch FROM min(k.bts)) * 1000)::bigint, count(*)
            FROM srv f JOIN kept k USING (resid) JOIN coresystem.server_system m USING (resid)
            WHERE f.ts BETWEEN to_timestamp(:start / 1000.0) AND to_timestamp(:end / 1000.0)
            GROUP BY 1, 2 ORDER BY 2""")
        step = HOUR_MS if level == "h" else 24 * HOUR_MS
        base_end = min(base_end, base_start + 2 * step)
        series = {name: [] for name in systems}
        base = {name: None for name in systems}
        with self.engine.connect() as db:
            rows = db.execute(sql, {"level": level, "start": start, "end": end,
                                    "bstart": base_start, "bend": base_end}).all()
        for system, ts, growth, top, base_avg, base_max, base_time, servers in rows:
            if system not in series:
                continue
            series[system].append([ts, growth, top])
            if base[system] is None:
                base[system] = {"avg": base_avg, "max": base_max, "time": base_time, "servers": servers}
        return {"series": series, "base": base}

