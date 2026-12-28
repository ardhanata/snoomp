# Snoomp 🛰️

[![Version](https://img.shields.io/badge/version-1.8.0-blue.svg)](https://github.com/ardhanata/snoomp)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![FastAPI](https://img.shields.io/badge/backend-FastAPI-009688.svg?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com)
[![React](https://img.shields.io/badge/frontend-React%2018%20%2B%20Vite-61DAFB.svg?logo=react&logoColor=black)](https://react.dev)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13-3776AB.svg?logo=python&logoColor=white)](https://python.org)
[![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20Docker-lightgrey.svg)](https://github.com/ardhanata/snoomp)

> **Enterprise Multi-Protocol Infrastructure Observability & Uptime Monitoring**  
> High-performance, self-hosted monitoring with real-time WebSocket telemetry, Apprise multi-channel alerting (80+ providers), and single-command Docker deployment.

---

## 🌟 Highlights & Capabilities

### 🌐 Multi-Protocol Target Monitoring
Snoomp continuously probes external and internal fleet services across critical enterprise protocols:
- **HTTP / HTTPS**: Response latency, status code verification, custom headers, and TLS/SSL certificate validation.
- **ICMP Ping**: Real-time packet loss and round-trip latency metrics.
- **TCP Port**: Instant socket connect tests for custom service ports.
- **DNS Query**: Validates DNS resolution for `A`, `AAAA`, `CNAME`, `MX`, and `TXT` records against custom or system resolvers.
- **SSH Host Telemetry**: Secure key-based or password authentication, executing in-depth telemetry (accurate CPU utilization via `%idle` sampling, memory usage, and disk volume capacity).
- **SNMP v2c / v3**: Device hardware polling (CPU, RAM, bandwidth, interface state) via PySNMP.
- **Databases**: Real-time connection and verification query polling for **PostgreSQL / TimescaleDB**, **MongoDB**, and **Redis**.

### 🔔 Apprise Alerting & Multi-Channel Notifications
Full notification management with instant testing, custom titles, default channel auto-assignment, and per-monitor channel selection:
- **Direct Native Channels**: Discord (rich color embeds & on-call role pings), Telegram (HTML markdown alerts), Slack (rich attachments), and Webhooks (custom headers & payloads).
- **Universal Apprise Engine**: Native in-process Python Apprise integration supporting **80+ providers** without external CLI daemons:
  - **Email / SMTP** (with TLS/SSL authentication)
  - **Microsoft Teams**
  - **Gotify** & **Ntfy**
  - **Pushover** & **Twilio**
  - Multi-URI routing (send to multiple notification targets simultaneously)
- **Lifecycle Alerts**: Dispatches `🔴 [DOWN]`, `⚠️ [WARNING]`, and `✅ [RECOVERED]` notifications with duration, response times, and failure reasons.

### 📊 Modern Fleet UI & Executive Dashboards
- **Real-Time WebSockets**: Instant status indicator updates without page reloading.
- **Executive Overview**: High-level radial health gauges, SLA compliance tracking (99.9% / 99.0% / 95.0%), and incident timelines.
- **Fleet Tagging & Batch Editing**: Group targets by environment (`PROD`, `STG`, `DEV`), role, or application; batch-edit intervals and thresholds across hundreds of monitors simultaneously.
- **Public Status Pages**: Share real-time status and incident announcements with external stakeholders.

---

## Core System TV dashboard

A public, read-only executive page for the monitoring-room TV at `http://<host>:8008/dashboard/coresystem/`,
fed by ManageEngine Applications Manager (AppMan).

1. Put the AppMan API key in `.env`: `APPMAN_APIKEY=...`
2. Prepare the data folder (the API runs as uid 10001):
   `sudo mkdir -p data/coresystem/import && sudo chown -R 10001:10001 data/coresystem`
3. Optional: copy a `config.json` (systems, AppMan group IDs, thresholds) into `data/coresystem/` to override the built-in one.
4. `docker compose up -d --build`, then check `docker compose logs api | grep -i "core system"`.

History: Snoomp records hourly and daily averages from the live data by itself. To backfill older history,
copy CSVs exported from the AppMan database (`make_export.py --per-server`) into `data/coresystem/import/`;
they are imported within a minute into the `coresystem` schema and replace live rows in the same period.

After a restart the page shows the last saved values (`data/coresystem/state.json`) straight away and
dims them only if AppMan is still unreachable after two minutes.

---

## 🚀 Quick Start

Snoomp runs as a Docker Compose stack on Linux. The frontend is compiled into
the backend image and served same-origin, so the image tag is the entire
artifact — the UI and API cannot drift apart, and the host needs no Node.

**Requirements:** Linux host with Docker Engine 24+ and the Compose plugin.

### Method 1: One-Liner Install (Curl & Bash from GitHub)

On any clean Linux server with Docker installed:
```bash
curl -fsSL https://raw.githubusercontent.com/ardhanata/snoomp/main/install.sh | sudo bash
```

Or non-interactively for automated deployments:
```bash
curl -fsSL https://raw.githubusercontent.com/ardhanata/snoomp/main/install.sh | sudo bash -s -- --unattended --domain monitor.yourdomain.com
```

### Method 2: Git Clone

```bash
git clone https://github.com/ardhanata/snoomp.git /opt/snoomp
cd /opt/snoomp
sudo ./install.sh
```

`install.sh` validates host prerequisites, auto-generates 48-byte cryptographic keys (`JWT_SECRET`, `POSTGRES_PASSWORD`), configures ports/origins, builds and launches the containers, and outputs your initial administrator credentials.

> 📖 **Deploying to a remote server, setting up SSL with Nginx/Caddy, or migrating data?**  
> See the complete [**Production Deployment Guide**](docs/DEPLOYMENT.md).

### Remote Push (from Workstation to Server)

```bash
./scripts/deploy-remote.sh user@your-server-ip /opt/snoomp --install
```

### Manual Docker Compose Start

```bash
cp .env.example .env
# Set JWT_SECRET and POSTGRES_PASSWORD in .env
#   openssl rand -base64 48   # JWT_SECRET
#   openssl rand -base64 32   # POSTGRES_PASSWORD

docker compose up -d --build
```

Open `http://<host>:8008`. On first run the admin password is generated and
printed once:

```bash
docker compose logs api | grep -A5 FIRST-RUN
```

Set `SNOOMP_ADMIN_PASSWORD` in `.env` beforehand to choose it yourself.

### Updating

```bash
git pull
docker compose up -d --build
```

Both containers are replaced together. To roll back, check out the previous
tag and rebuild — the data stays in the folders under `data/`.

### Configuration

All settings live in `.env`; see `.env.example` for the annotated list. The
two required values are `JWT_SECRET` and `POSTGRES_PASSWORD`. Set
`ALLOWED_ORIGINS` to the URL users actually visit, e.g.
`http://10.100.244.3:8008`.

To monitor a Windows server through WinRM, prepare it as described in [deploy/windows](deploy/windows/README.md).

### Encryption of credentials

Passwords, keys and webhooks of monitored systems are encrypted in the database. The master key is a file
outside the database, `.env` and the backups, and Snoomp does not start without it. Keep a copy in a safe place:
without the key the credentials are lost.

```bash
sudo sh scripts/create-key.sh                                          # once, before the first start
docker compose exec api python -m app.vault status                     # what is encrypted
docker compose exec api python -m app.vault --help                     # change of keys, rollback, loss of the key
```

### Notes on the container setup

- **`NET_RAW`** is granted to `api` and `worker` for ICMP. Containers still run
  as a non-root user; this grants one capability rather than the root set.
- **Postgres is not published** to the host — only the app containers reach it.
  Uncomment the `ports` block in `docker-compose.yml` to attach a SQL client.
- **Outbound monitoring** (ping, SNMP, SSH, TCP, DNS) works over the default
  bridge network. `network_mode: host` is only needed if targets must reach
  Snoomp inbound on arbitrary ports.

### Migrating from a previous Windows install

The Windows executable, installer and in-app updater have been removed;
Compose is the only supported deployment. To carry existing data across:

```bash
# On the old Windows host, with its PostgreSQL running:
pg_dump -U snoomp_admin -d snoomp_db -Fc -f snoomp.dump

# On the new Linux host, after `docker compose up -d`:
docker compose cp snoomp.dump db:/tmp/snoomp.dump
docker compose exec db pg_restore -U snoomp_admin -d snoomp_db --clean --if-exists /tmp/snoomp.dump
docker compose restart api worker
```

SQLite is no longer supported: Snoomp does not start with a `sqlite://` URL. Export such a
database to PostgreSQL first.

---

## 🛠️ Technology Stack

| Layer | Technologies |
| :--- | :--- |
| **Backend** | Python 3.11+, FastAPI, Uvicorn, SQLAlchemy, Alembic, Celery, Apprise, AsyncSSH, PySNMP, Psycopg2 |
| **Frontend** | React 18, TypeScript, Vite, Recharts, Phosphor Icons, plain CSS |
| **Data Layer** | PostgreSQL 16 / TimescaleDB, Redis 7 |
| **Packaging** | Multi-stage Docker image (frontend baked in), Docker Compose |

---

## 🧪 Development & Testing

```bash
# Backend unit & integration tests:
cd backend
python -m venv venv
source venv/bin/activate
pip install -r requirements-test.txt
pytest

# Frontend development:
cd frontend
npm ci
npm run dev

# Interface tests, in Google Chrome against a running Snoomp WITHOUT monitors (they make and delete data):
cd ui-tests
npm ci --ignore-scripts
UI_TEST_URL=http://localhost:8008 UI_TEST_PASSWORD=<admin password> npx playwright test
npm run lint
```

### Changing the database

Snoomp changes its database itself at each start, all or nothing, with the numbered files in
`backend/app/migrations/versions`. After a change of a model, make the next file and read it:

```bash
cd backend && alembic revision --autogenerate -m "what changes"
```

A migration only adds. Then the version before still works with the database after a rollback. CI
fails when the models and the migrations differ. On the server, this shows the version of the database:

```bash
docker compose exec api python -m app.migrate status
```

### Updating dependencies

Versions are written in `backend/requirements.in`; `backend/requirements.txt` locks all of them,
including indirect ones, and is generated. Releases younger than 14 days are not used.

```bash
python scripts/update-deps.py --upgrade          # monthly
python scripts/update-deps.py --now PACKAGE      # security fix that cannot wait
python scripts/update-deps.py                    # after editing requirements.in
```

Commit the result on a branch and open a pull request. Merge only when CI is green: its `stack`
job builds the image and requires a real check to pass through the worker. Update `celery`, `kombu`
and `redis` together, in a pull request of their own.

For the frontend: `cd frontend && npm update` (npm 11 or later applies the same 14 days).

### Is Snoomp itself working?

`GET /api/health` returns 200 while checks are being recorded and 503 when they have stopped. Point a
monitoring tool on another machine at it. Snoomp also alerts its default notification channels when
checks stop, but it cannot report that its own server is down.

---

## 📄 License

This project is licensed under the [MIT License](LICENSE).  
Copyright (c) 2026 Ardhanata and Snoomp Contributors.
