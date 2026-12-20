# WatchDog

**English** | [简体中文](README.zh-CN.md)

A small, dependency-light watchdog for machines that must stay online.

A client running on the monitored host sends an HTTP heartbeat every **10 seconds**.
A FastAPI server on a remote host records the heartbeats, shows every client on a
web dashboard, and sends an email alert when a client has missed several heartbeats.
When the client comes back, a recovery email is sent as well.

> **GPU reporting is deferred for now.** The monitored machine's `nvidia-smi` is
> broken, so the client only reports heartbeats. The API keeps an optional `gpu`
> field for a future extension; see [GPU status](#gpu-status-deferred).

---

## Table of contents

- [How it works](#how-it-works)
- [Features](#features)
- [Repository layout](#repository-layout)
- [Requirements](#requirements)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Email alerts](#email-alerts)
- [HTTP API](#http-api)
- [Dashboard](#dashboard)
- [Deployment](#deployment)
- [GPU status (deferred)](#gpu-status-deferred)
- [Security notes](#security-notes)
- [Troubleshooting](#troubleshooting)

---

## How it works

```text
 Monitored host (client)                         Remote server (47.93.124.173:8000)
 ┌─────────────────────┐   POST /api/heartbeat  ┌──────────────────────────────────┐
 │ watchdog.py          │   every 10 seconds     │ FastAPI app                      │
 │  - hostname / uptime │ ─────────────────────> │  - SQLite persistence            │
 │  - client id / token │ <───────────────────── │  - background Monitor task       │
 └─────────────────────┘     200 OK (JSON)       │      - offline after 3 misses    │
                                                 │      - SMTP 163 email alert      │
 Browser                                         │      - recovery email            │
 ┌─────────────────────┐   GET / (every 5 s)     │                                  │
 │ dashboard            │ <───────────────────── │  - /api/status                   │
 └─────────────────────┘                         └──────────────┬───────────────────┘
                                                                │ SMTP SSL 465
                                                                ▼
                                                  alerts@example.com (configurable)
```

1. The client POSTs a JSON heartbeat to `/api/heartbeat` every 10 seconds.
2. The server stores the heartbeat in SQLite and updates the client's state.
3. A background task checks all clients every 2 seconds. If the last heartbeat is
   older than `10 s × 3 = 30 s`, the client is marked offline and an email is sent.
4. If the client reports again, a recovery email is sent and the status turns green.
5. The dashboard polls `/api/status` every 5 seconds and renders the state.

The server keeps its state in SQLite, so a server restart does not forget clients.
A short startup grace period (2 heartbeat intervals) prevents false alerts after a
server restart.

## Features

- **Simple protocol** — one JSON POST, standard-library client, no agent framework.
- **Configurable policy** — heartbeat interval, missed-beat threshold, check period,
  alert retry and repeat interval are all environment variables.
- **Email alerts** — 163 SMTP over SSL, bilingual plain-text email with hostname, IP,
  last heartbeat, missed count and dashboard link; recovery email on comeback.
- **Persistent state** — SQLite (`WAL` mode) stores clients and the last 2,000 events.
- **Live dashboard** — dark, responsive, dependency-free HTML/CSS/JS; no CDN, so it
  works even when the server cannot reach the public internet.
- **Heartbeat authentication** — optional shared token (`X-Watchdog-Token`).
- **systemd ready** — server unit and client user unit included.
- **One-command deploy** — push to GitHub, `git pull` on the server, restart, health check.

## Repository layout

```text
watch-dog/
├── client/
│   ├── watchdog.py             # heartbeat client (standard library only)
│   ├── config.example.json     # client config template
│   ├── requirements.txt        # no third-party dependencies
│   └── run.sh                  # development launcher
├── server/
│   ├── app.py                  # FastAPI app, routes, lifespan
│   ├── settings.py             # WD_* environment configuration
│   ├── store.py                # SQLite persistence
│   ├── monitor.py              # offline detection & alert loop
│   ├── notifier.py             # 163 SMTP email sender / test CLI
│   ├── static/                 # dashboard (index.html, style.css, app.js)
│   ├── .env.example            # server config template (no real secrets)
│   ├── requirements.txt
│   └── run.sh
├── deploy/
│   ├── deploy.sh               # push + remote pull + restart + health check
│   ├── install_server.sh       # install systemd unit on the server
│   ├── install_client.sh       # install systemd user unit locally
│   ├── watch-dog-server.service
│   └── watch-dog-client.service
├── README.md                   # this file
└── README.zh-CN.md             # Chinese documentation
```

## Requirements

| Component | Requirements |
| --- | --- |
| Server | Python 3.10+, FastAPI, Uvicorn (the remote host already has both) |
| Client | Python 3.8+, Linux (uses `/proc/uptime`; gracefully falls back to `null`) |
| Email | A 163 mailbox and its **SMTP authorization code** (not the web password) |
| Service | systemd on both hosts (optional, for automatic restart) |

The client deliberately uses only the Python standard library
(`urllib`, `json`, `logging`, `signal`, …), so nothing needs to be installed on the
monitored machine.

## Quick start

### 1. Start the server

```bash
git clone git@github.com:Qiao712/watch-dog.git
cd watch-dog

cp server/.env.example server/.env
# Edit server/.env:
#   WD_SMTP_USER / WD_SMTP_PASSWORD / WD_ALERT_TO
#   WD_TOKEN (generate a random value)
#   WD_PUBLIC_URL (dashboard URL used in emails)

python3 -m pip install -r server/requirements.txt
cd server
./run.sh
# Dashboard: http://127.0.0.1:8000/
```

Send a test email before relying on alerts:

```bash
cd server
python3 notifier.py
```

### 2. Start the client

```bash
cd watch-dog
cp client/config.example.json client/config.json
# Edit client/config.json:
#   server_url  -> http://<server-ip>:8000
#   client_id   -> a unique, stable name (letters/digits/._:-)
#   token       -> same value as WD_TOKEN on the server

cd client
python3 watchdog.py --config config.json --once   # test one heartbeat
python3 watchdog.py --config config.json          # run continuously
```

The client logs to stdout and to `client/logs/client.log` (rotating, 2 MB per
file, 4 files total).

### 3. Install as services (recommended)

**Server (remote, as root):**

```bash
ssh root@<server-ip>
cd /root/watch-dog
./deploy/install_server.sh
systemctl status watch-dog-server
journalctl -u watch-dog-server -f
```

**Client (monitored host, no root):**

```bash
cd /home/qiaohr/watch-dog
./deploy/install_client.sh
systemctl --user status watch-dog-client
journalctl --user -u watch-dog-client -f
```

`install_client.sh` substitutes `%h/watch-dog` in the unit with the actual project
path, so it also works if the checkout lives elsewhere.

## Configuration

### Server environment variables

All variables are optional except SMTP credentials and the recipient. They can be
placed in `server/.env`, the project-root `.env`, or the systemd `EnvironmentFile`.

| Variable | Default | Description |
| --- | --- | --- |
| `WD_HOST` | `0.0.0.0` | Bind address (used by `python3 app.py`) |
| `WD_PORT` | `8000` | Bind port (used by `python3 app.py`) |
| `WD_DB_PATH` | `data/watchdog.db` | SQLite path, relative to `server/` |
| `WD_HEARTBEAT_INTERVAL` | `10` | Expected heartbeat interval in seconds |
| `WD_OFFLINE_AFTER_MISSES` | `3` | Missed beats before offline; threshold = interval × misses |
| `WD_CHECK_INTERVAL` | `2.0` | Monitor loop period in seconds |
| `WD_EMAIL_ENABLED` | `true` | Master switch for email |
| `WD_SMTP_HOST` | `smtp.163.com` | SMTP host |
| `WD_SMTP_PORT` | `465` | 465 = SSL, other ports use STARTTLS |
| `WD_SMTP_USER` | — | 163 login account |
| `WD_SMTP_PASSWORD` | — | 163 SMTP authorization code |
| `WD_ALERT_FROM` | same as user | From address |
| `WD_ALERT_TO` | — | Alert recipient (comma-separated is not supported; use one address) |
| `WD_ALERT_REPEAT_MINUTES` | `30` | Repeat an offline alert every N minutes; `0` = once |
| `WD_ALERT_RETRY_SECONDS` | `60` | Retry delay after a failed send |
| `WD_TOKEN` | empty | If set, heartbeats must carry `X-Watchdog-Token` |
| `WD_TIMEZONE` | `Asia/Shanghai` | Time zone for UI and email timestamps |
| `WD_SITE_NAME` | `WatchDog` | Sender display name in alert emails |
| `WD_PUBLIC_URL` | empty | Dashboard URL included in emails |

### Client configuration (`client/config.json`)

| Key | Default | Description |
| --- | --- | --- |
| `server_url` | `http://127.0.0.1:8000` | Base URL of the server |
| `client_id` | hostname | Stable unique id; invalid characters are replaced with `-` |
| `token` | empty | Must match `WD_TOKEN` when the server enables it |
| `heartbeat_interval` | `10` | Seconds between heartbeats (≥ 1) |
| `request_timeout` | `5` | HTTP timeout; must be **smaller** than the interval |
| `log_file` | `logs/client.log` | Rotating log path, relative to `client/` |

Environment overrides: `WATCHDOG_SERVER_URL`, `WATCHDOG_CLIENT_ID`,
`WATCHDOG_TOKEN`, `WATCHDOG_INTERVAL`, `WATCHDOG_TIMEOUT`, `WATCHDOG_LOG_FILE`.
CLI overrides: `--server`, `--client-id`, `--token`, `--interval`, `--timeout`,
`--once`, `--verbose`.

## Email alerts

The server sends through `smtp.163.com:465` using SSL and the mailbox's SMTP
authorization code.

- **Offline alert** — sent once when the client crosses the missed-heartbeat
  threshold. Includes hostname, client id, IP, platform, last heartbeat, silent
  duration, missed count, threshold and server time.
- **Repeat alert** — while still offline, repeated every `WD_ALERT_REPEAT_MINUTES`
  (default 30, set `0` to disable).
- **Recovery email** — sent when a heartbeat arrives after an offline period.
- **Retry** — failed SMTP sends are recorded as events and retried after
  `WD_ALERT_RETRY_SECONDS` (default 60).
- **Dashboard link** — included when `WD_PUBLIC_URL` is set.

Test the credentials without touching the monitor:

```bash
cd server
python3 notifier.py
```

If 163 returns `535 Error: authentication failed`, the value is not an SMTP
authorization code (enable POP3/SMTP/IMAP in the 163 web settings and generate a new
one). Check the spam folder if the email does not arrive.

## HTTP API

Interactive docs: `http://<server>:8000/docs`.

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/api/heartbeat` | Register/update a client heartbeat |
| `GET` | `/api/status?events=20` | Dashboard payload: clients, stats, config, events |
| `GET` | `/api/clients` | Client list only |
| `GET` | `/api/health` | Liveness probe |
| `GET` | `/` | Dashboard HTML |

Heartbeat example:

```bash
curl -X POST http://47.93.124.173:8000/api/heartbeat \
  -H 'Content-Type: application/json' \
  -H 'X-Watchdog-Token: <token>' \
  -d '{
    "client_id": "iic-bc-3090-05",
    "hostname": "iic-bc-3090-05",
    "platform": "Linux 6.8.0 (x86_64)",
    "version": "1.0.0",
    "uptime_seconds": 67861.7
  }'
```

Response:

```json
{
  "ok": true,
  "client_id": "iic-bc-3090-05",
  "registered": false,
  "recovered": false,
  "server_time": 1797757599.21,
  "server_time_iso": "2026-12-20T17:06:39+08:00",
  "heartbeat_interval": 10,
  "offline_after_misses": 3,
  "offline_threshold_seconds": 30
}
```

The optional `gpu` object is accepted but currently ignored by the client and not
persisted. A malformed or missing token returns `401`.

## Dashboard

`http://47.93.124.173:8000/` — auto-refreshes every 5 seconds:

- summary cards: total / online / offline clients and total heartbeats;
- per-client row: status badge, hostname + id, IP, last heartbeat (relative and
  absolute), missed beats, heartbeat count, host uptime, platform and version;
- recent events: registration, offline, alert sent/failed/disabled, recovery;
- footer shows the current heartbeat policy and server clock.

The page is self-contained: no CDN, no build step, no JavaScript framework.

## Deployment

The current deployment uses:

- GitHub repository: `git@github.com:Qiao712/watch-dog.git`
- Remote host: `root@47.93.124.173`, project at `/root/watch-dog`
- Public dashboard: `http://47.93.124.173:8000/`
- systemd service: `watch-dog-server.service`
- Local client: systemd **user** service `watch-dog-client.service`

### First-time server setup

```bash
# 1. Push the repository from the development machine (SSH remote)
git remote set-url origin git@github.com:Qiao712/watch-dog.git
git push -u origin main

# 2. SSH into the server and clone via git
ssh root@47.93.124.173
git clone git@github.com:Qiao712/watch-dog.git /root/watch-dog

# 3. Create the server secret file (never commit it)
cd /root/watch-dog
cp server/.env.example .env
chmod 600 .env
vi .env        # set WD_SMTP_USER, WD_SMTP_PASSWORD, WD_ALERT_TO, WD_TOKEN, ...
```

The server needs outbound access to `smtp.163.com:465`. The old application that
occupied port 8000 (`/root/question-bank-system/app.py`, PID 53680) was stopped so
WatchDog can bind the port:

```bash
ss -ltnp | grep ':8000 '
kill <old-pid>          # graceful
# kill -9 <old-pid>     # only if it does not exit
```

Install and start the service:

```bash
cd /root/watch-dog
./deploy/install_server.sh
```

The script refuses to start if port 8000 is occupied by another process.

### Update an existing deployment

```bash
cd /home/qiaohr/watch-dog
./deploy/deploy.sh
```

The script performs a syntax check, `git push`, remote `git pull --ff-only`,
`systemctl restart watch-dog-server` and `GET /api/health`. It does not touch
`/root/watch-dog/.env` or the SQLite database (both are untracked).

## GPU status (deferred)

The original plan also reported GPU status once per minute. The monitored host's
NVIDIA driver/`nvidia-smi` is currently broken (`nvidia-smi` hangs), so GPU
collection has been intentionally left out:

- the client never calls `nvidia-smi` or NVML;
- the heartbeat schema still accepts an optional `gpu` object, so the protocol can
  be extended without breaking the server;
- once the driver is repaired, add a collector that samples GPU utilization,
  memory and temperature with a hard subprocess timeout, send it at most once per
  60 seconds, and add a column (for example `gpu_json`) to persist it.

## Security notes

- `server/.env`, `client/config.json`, `data/`, and `logs/` are git-ignored. Only
  `.env.example` is committed.
- The dashboard and read-only APIs are public on port 8000. They expose hostnames,
  IPs, platforms and heartbeat times; do not publish the port more widely than
  necessary. The heartbeat **write** endpoint is protected by `WD_TOKEN`.
- The SMTP authorization code is as sensitive as a password. Rotate it if leaked.
- SSH key authentication was installed for `root@47.93.124.173` to support
  passwordless `git pull`/systemd operations. Remove
  `~/.ssh/authorized_keys` entries if that is not desired.
- Run the server as a non-root user if the deployment policy allows it; the included
  unit uses root only because the project lives under `/root`.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| `401 invalid X-Watchdog-Token` | `client/config.json` token vs. `WD_TOKEN` in `server/.env` |
| Dashboard shows no clients | Client service running? `journalctl --user -u watch-dog-client -f`; `curl http://<server>:8000/api/health` |
| Client logs `network error` | Server firewall/security group allows TCP 8000; server is running |
| Offline email not received | `python3 server/notifier.py`; 163 SMTP authorization code; spam folder; `journalctl -u watch-dog-server` |
| `Address already in use` | `ss -ltnp \| grep :8000`; stop the old process before starting the server |
| Emails sent every check | `WD_ALERT_RETRY_SECONDS` too low or SMTP failing; inspect events in the dashboard |
| Wrong timestamps | Set `WD_TIMEZONE=Asia/Shanghai`; server clock via `timedatectl` |
| Server restarts produce alerts | Clients should reconnect within 2 intervals; the monitor has a startup grace period, check network |

---

Maintained for the `iic-bc-3090-05` host and the Aliyun server at
`47.93.124.173`. See [README.zh-CN.md](README.zh-CN.md) for the Chinese version.
