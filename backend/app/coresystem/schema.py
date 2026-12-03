"""DDL skema coresystem di database Snoomp. Disimpan sebagai modul Python karena *.sql
ter-ignore oleh .gitignore dan .dockerignore proyek ini."""

SCHEMA_SQL = r"""
-- Riwayat utilisasi dashboard Core System, di database Snoomp (skema coresystem).
-- Dijalankan otomatis saat backend start. Aman dijalankan ulang.
--
-- fact_server  : nilai per server per jam ('h') dan per hari ('d') dari arsip AppMan;
--                total dan samples disimpan apa adanya supaya rata-rata gabungan tetap tepat.
-- fact_system  : ringkasan per sistem yang dibaca dashboard; dihitung ulang dari fact_server
--                oleh coresystem.refresh_fact_system(), atau diisi langsung dari CSV ringkasan lama.
-- server_system: keanggotaan server di sistem (satu server boleh ada di lebih dari satu sistem).

CREATE SCHEMA IF NOT EXISTS coresystem;

CREATE TABLE IF NOT EXISTS coresystem.dim_system (
  system text PRIMARY KEY CHECK (system ~ '^[A-Za-z0-9 _-]{1,40}$')
);

CREATE TABLE IF NOT EXISTS coresystem.server_system (
  resid      bigint NOT NULL,
  system     text   NOT NULL REFERENCES coresystem.dim_system,
  first_seen timestamptz NOT NULL,
  last_seen  timestamptz NOT NULL,
  PRIMARY KEY (resid, system)
);

CREATE TABLE IF NOT EXISTS coresystem.fact_server (
  level   char(1) NOT NULL CHECK (level IN ('h', 'd')),
  metric  text    NOT NULL CHECK (metric IN ('cpu', 'mem', 'disk')),
  resid   bigint  NOT NULL,
  ts      timestamptz NOT NULL,
  total   double precision NOT NULL,
  samples bigint  NOT NULL CHECK (samples >= 0),
  min     double precision,
  max     double precision,
  PRIMARY KEY (level, metric, resid, ts)
) PARTITION BY RANGE (ts);

-- Baris di luar partisi bulanan jatuh ke sini, jadi impor tidak gagal karena partisi belum ada.
CREATE TABLE IF NOT EXISTS coresystem.fact_server_lain PARTITION OF coresystem.fact_server DEFAULT;

-- Asal baris: 'a' = arsip AppMan (impor CSV), 'l' = dicatat Snoomp dari data langsung.
-- Impor arsip menggantikan baris 'l' di rentangnya; catatan langsung tidak pernah mengubah baris 'a'.
ALTER TABLE coresystem.fact_server ADD COLUMN IF NOT EXISTS src char(1) NOT NULL DEFAULT 'a' CHECK (src IN ('a', 'l'));

CREATE TABLE IF NOT EXISTS coresystem.fact_system (
  level   char(1) NOT NULL CHECK (level IN ('h', 'd')),
  system  text    NOT NULL REFERENCES coresystem.dim_system,
  metric  text    NOT NULL CHECK (metric IN ('cpu', 'mem', 'disk')),
  ts      timestamptz NOT NULL,
  avg     numeric(6, 2) NOT NULL,
  min     double precision,
  max     double precision,
  servers integer,
  PRIMARY KEY (level, system, metric, ts)
);

CREATE TABLE IF NOT EXISTS coresystem.load_log (
  id        bigserial PRIMARY KEY,
  loaded_at timestamptz NOT NULL DEFAULT now(),
  source    text NOT NULL,
  kind      text NOT NULL,
  rows_in   bigint NOT NULL,
  ts_from   timestamptz,
  ts_to     timestamptz
);

-- Partisi bulanan fact_server untuk [p_from, p_to). Baris yang sudah ada di partisi default dipindahkan.
CREATE OR REPLACE FUNCTION coresystem.ensure_partitions(p_from date, p_to date) RETURNS integer
LANGUAGE plpgsql SET search_path = coresystem, pg_temp AS $$
DECLARE
  m date := date_trunc('month', p_from)::date;
  nxt date;
  made integer := 0;
  part text;
BEGIN
  WHILE m < p_to LOOP
    nxt := (m + interval '1 month')::date;
    part := format('fact_server_%s', to_char(m, 'YYYYMM'));
    IF to_regclass('coresystem.' || part) IS NULL THEN
      EXECUTE format('CREATE TABLE coresystem.%I (LIKE coresystem.fact_server INCLUDING DEFAULTS INCLUDING CONSTRAINTS)', part);
      EXECUTE format('INSERT INTO coresystem.%I SELECT * FROM coresystem.fact_server_lain WHERE ts >= %L AND ts < %L', part, m, nxt);
      EXECUTE format('DELETE FROM coresystem.fact_server_lain WHERE ts >= %L AND ts < %L', m, nxt);
      EXECUTE format('ALTER TABLE coresystem.fact_server ATTACH PARTITION coresystem.%I FOR VALUES FROM (%L) TO (%L)', part, m, nxt);
      made := made + 1;
    END IF;
    m := nxt;
  END LOOP;
  RETURN made;
END $$;

-- Ringkasan per sistem untuk [p_from, p_to) dengan aturan dashboard:
-- rata-rata tertimbang jumlah sampel, dan disk hanya dari server di atas 0 dan di bawah 80%.
CREATE OR REPLACE FUNCTION coresystem.refresh_fact_system(p_from timestamptz, p_to timestamptz) RETURNS bigint
LANGUAGE plpgsql SET search_path = coresystem, pg_temp AS $$
DECLARE n bigint;
BEGIN
  DELETE FROM fact_system WHERE ts >= p_from AND ts < p_to;
  INSERT INTO fact_system (level, system, metric, ts, avg, min, max, servers)
  SELECT f.level, s.system, f.metric, f.ts,
         round((sum(f.total) / nullif(sum(f.samples), 0))::numeric, 2),
         min(f.min), max(f.max), count(DISTINCT f.resid)
  FROM fact_server f JOIN server_system s USING (resid)
  WHERE f.ts >= p_from AND f.ts < p_to
    AND (f.metric <> 'disk' OR (f.total > 0 AND f.total / nullif(f.samples, 0) < 80))
  GROUP BY 1, 2, 3, 4
  HAVING sum(f.samples) > 0;
  GET DIAGNOSTICS n = ROW_COUNT;
  RETURN n;
END $$;

CREATE OR REPLACE VIEW coresystem.v_server AS
SELECT f.level, s.system, f.metric, f.resid, f.ts,
       round((f.total / nullif(f.samples, 0))::numeric, 2) AS avg, f.min, f.max
FROM coresystem.fact_server f JOIN coresystem.server_system s USING (resid);
"""
