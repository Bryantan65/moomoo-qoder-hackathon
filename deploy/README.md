# VPS deployment assets — prepared, not deployed

Status 2026-11-18: **reference assets only.** Nothing in this directory has been executed against the VPS, and no
server was accessed. The files were written on 2026-11-17 for a Docker Compose deployment. The deployment decision on
2026-11-18 is to run **natively** on the existing OVHcloud VPS-1 — Ubuntu 24.04 LTS, 2 vCPU, 3.7 GB RAM, 40 GB SSD —
with systemd, a Python 3.12 venv and the existing Caddy 2.6.2. The VPS reviewer adapts this material; the Docker files
are unchanged and are not required by the native path.

Scope: read-only monitoring plus Strategy A signal runs. **Order delivery, autonomous trading and real-money trading
stay disabled** (`allow_order_submission=false`, `automation_enabled=false`, `mode=dry_run`, `CONTROL_TOKEN` empty).

Target: existing OVHcloud VPS-1 — Ubuntu 24.04 LTS, 2 vCores, 3.7 GB RAM, 40 GB SSD.
`deploy/.env` and `deploy/secrets/` are gitignored and must be created on the server.

## Files and assumptions

| File | What it is | Assumes |
| --- | --- | --- |
| `deploy/README.md` | This plan, inventory and open facts. | — |
| `deploy/docker-compose.yml` | Backend + web stack. **Expects Docker Engine + Compose v2.** | Project directory `/opt/tradingdesk/deploy`; publishes `127.0.0.1:8000`; web container uses host networking (80/443); mounts `../data`, `../config:ro`, `./secrets/moomoo`; containers run as uid/gid 1000; interpolates `deploy/.env`. Backend env allowlist: `MOOMOO_ACCOUNT_ID=5829922`, `MOOMOO_MARKET_ID=100`, `MOOMOO_ALLOW_ORDERS=false`, `EXECUTION_AUTOMATION=false`, empty `CONTROL_TOKEN` / `EXECUTION_AGENT_TOKEN`. |
| `deploy/.env.example` | Variable template; contains no secrets. Copy to `deploy/.env` on the server with mode 600. | `DOMAIN` must resolve publicly; Caddy reads `ACME_EMAIL`, `BASIC_AUTH_USER`, `BASIC_AUTH_HASH`. Single-quote the bcrypt hash, or Compose reads `$2a$…` as interpolation. |
| `deploy/Caddyfile` | Site block: automatic TLS, HTTP Basic Auth, `/api/*` → `127.0.0.1:8000`, unauthenticated `/healthz`, SPA fallback. **Written for the `caddy:2.8` container**; the directives exist in host Caddy 2.6.2, but paths (`/srv`) and the global block need adapting. | Public hostname, ports 80/443 reachable for ACME, backend on loopback **started with `--proxy-headers --forwarded-allow-ips 127.0.0.1`** (see §8). |
| `deploy/backend/Dockerfile` | FastAPI image with Node and the moomoo CLI. **Expects Docker**; needs network during build. | `python:3.12-slim-bookworm`; creates user `desk` (uid 1000), `HOME=/home/desk`; installs `@moomoo/moomoo-cli@0.5.0` with `MOOMOO_CLI_LIBC=glibc`; app at `/app`, DB at `/app/data`. |
| `deploy/backend/healthcheck.py` | Container health probe. | Python stdlib only; GET `127.0.0.1:8000/api/health`. |
| `deploy/web/Dockerfile` | Dashboard image: Node 20 build stage, Caddy 2.8 runtime. **Expects Docker.** | Builds `frontend/` with `npm ci`; serves the bundle from `/srv` using `deploy/Caddyfile`. |
| `deploy/systemd/tradingdesk.service` | Brings the stack up at boot / down. **Expects Docker**; runs as root. | `docker.service` enabled, `/opt/tradingdesk/deploy`, `/usr/bin/docker`. |
| `deploy/systemd/tradingdesk-signals.service` + `.timer` | Strategy A signal run at 10:01, 10:31 … 15:31, 16:01 ET. | `docker compose run --rm -T --no-deps backend python -m app.signal_runner`; `Persistent=true`; failure fires the alert unit. |
| `deploy/systemd/tradingdesk-backup.service` + `.timer` | Nightly backup at 02:30 ET. | Runs `scripts/backup.sh`; optional `/etc/tradingdesk/alert.env` for `RCLONE_REMOTE` and `ALERT_WEBHOOK_URL`. |
| `deploy/systemd/tradingdesk-opscheck.service` + `.timer` | Health check every 10 minutes. | `/usr/bin/python3` (stdlib), `/var/log/tradingdesk`, default `DESK_BASE_URL=http://127.0.0.1:8000`; optional webhook. |
| `deploy/systemd/tradingdesk-auth.service` + `.timer` | moomoo CLI keepalive, weekdays 07:00–19:40 ET. | `docker compose exec -T backend moomoo auth status`; this is a status read, not a guaranteed refresh (see Open facts). |
| `deploy/systemd/tradingdesk-alert@.service` | `OnFailure` hook used by the other units. | `/opt/tradingdesk/deploy/scripts/alert.sh`, optional `ALERT_WEBHOOK_URL` in `/etc/tradingdesk/alert.env`. |
| `deploy/scripts/backup.sh` | Online SQLite backup (`.backup` API), `integrity_check`, gzip, SHA-256, keep 30. | `sqlite3`, `gzip`, `sha256sum`; defaults `BASE_DIR=/opt/tradingdesk`, `DB_PATH=$BASE_DIR/data/trading.db`, `BACKUP_DIR=/var/backups/tradingdesk`; optional `rclone` when `RCLONE_REMOTE` is set; run as root. |
| `deploy/scripts/restore.sh` | Verified restore; stops the signal timer and backend, keeps `trading.db.pre-restore.<stamp>`. | **Destructive by design**; needs `sqlite3`, `systemctl`, `docker`, `curl`; installs the DB as 600 / uid 1000; asks for `RESTORE` unless `--yes`. |
| `deploy/scripts/alert.sh` | Posts `{"text": "..."}` to `ALERT_WEBHOOK_URL`. | `curl`; silently logs only when the variable is unset. |
| `deploy/scripts/opscheck.py` | Read-only monitor: backend health, safety flags, moomoo session, bar staleness during RTH, missed signal run, backup age, disk. | Python stdlib; env `DESK_BASE_URL`, `DESK_DB_DIR`, `DESK_BACKUP_DIR`, `DESK_OPS_LOG`, optional `ALERT_WEBHOOK_URL`; exits 1 on any critical result. |
| `deploy/secrets/moomoo/` | Expected mount for the CLI config and token (gitignored, **not in the repo**). | Created on the server with mode 700; only the backend container mounts it. |

Shared assumptions: public ports 80/443 (Caddy), loopback-only 8000 (backend) and 18888 (one-time OAuth callback);
paths `/opt/tradingdesk{,/data,/deploy}`, `/etc/tradingdesk`, `/var/backups/tradingdesk`, `/var/log/tradingdesk`;
deploy user `desk`, container uid/gid 1000, systemd units run as root; env vars as listed above; one public hostname
`${DOMAIN}` plus `127.0.0.1`. Files marked **Expects Docker** are the only ones tied to a container runtime.

## Open facts

Observed on 2026-11-17/18 SGT against the locally installed CLI (`moomoo version` → v0.5.0, windows/amd64), the CLI
package files, and this desk's SQLite records. Nothing below was executed on the VPS or on Linux/macOS.

**Where does the CLI store its OAuth token, and is `$HOME` respected?**
Observed: `moomoo config get token_file` → `C:\Users\Bryan\.moomoo\token.json`; that directory holds `config.json`,
`token.json` and CLI version stamps. The vendored Go binary contains the strings `os.UserHomeDir`, `.moomoo` and
`token.json`, and the npm shim only execs that binary. Go's `os.UserHomeDir()` returns `$HOME` on Linux/macOS, so the
expected path is `$HOME/.moomoo/token.json` and `HOME` is respected. If `HOME` is unset, Go returns an error, so a
systemd unit must set it. `token_file` is a config key and can point at a service-owned path instead.
Not verified: no Linux/macOS run was made, so the default path and `$HOME` behavior are inferred from the binary and
Go's documented `os.UserHomeDir` semantics.

**How long does the access token last, and was the 22:21 SGT refresh verified?**
Observed: login at `logged_in_at` 1794918074 (2026-11-17 20:21:14 SGT) with `expires_at` 1794925274 (22:21:14 SGT) —
exactly 7200 s. At 2026-11-17 ~23:52 SGT, `moomoo auth status --format json` returned `expires_at` 1794932489
(2026-11-18 00:21:29 SGT) with `logged_in_at` unchanged, so the token was refreshed at 22:21:29 SGT, 15 s after the old
expiry; `token.json` has mtime 22:21. Status remained `logged in` with identical permissions.
Not verified: which command triggered that refresh. There is no command log, and a status call at 23:52 SGT did not
move the expiry, so refresh-on-use for a still-valid token was not observed. Lifetime is 2 hours per issuance; the
22:21 SGT refresh is evidenced by the expiry change and file mtime, the "via auth status" attribution is not.

**Which OAuth scope is the current login?**
Observed from the same status call: `permissions.quote = true`, `permissions.trade = false`, `quote_permissions =
["quote:read", "quote:write"]`. The login is quote-only; no trade permission was granted (`quote:write` is a quote
permission label, not order permission).

**Is a 30m bar available one minute after its slot closes?**
Observed once, for the 10:00 ET slot on 2026-11-17: run `signal_A_1794927600` completed at 15:00:27.441053Z
(10:00:27 ET), evaluated `bar_ts` 1794927600 with `bar_age_seconds = 27`, `fresh = true` (limit 2700 s), after a refresh
returning 729 rows per symbol. The just-closed bar was usable 27 s after the close. Caveat recorded by the cloud run
7 minutes later: that first bar's `volume` was still partially populated (1.889M vs 6.06M cumulative quote volume);
OHLC and close were usable, and the runner uses close/VWAP only.
Not verified: other slots or other days. Every other recorded run used either that same 10:00 bar or the 16:00 ET bar
during the next pre-market (reported stale). Treat ":01 after the close" as supported by one observation, not as a
guarantee; the runner rejects stale bars rather than recording them late.


## 1. What runs where

```
Internet ──HTTPS 443──> Caddy (host network) ──basic auth──> static dashboard
                                  └── 127.0.0.1:8000 ──> FastAPI (uvicorn, 1 worker)
                                                              │
                                              SQLite WAL /opt/tradingdesk/data/trading.db
                                                              │
                                                    moomoo CLI (read-only sim/quote commands)

systemd timers (America/New_York calendar):
  signals   :01 after each completed 30m RTH bar (10:01 … 15:31, 16:01)
  backup    nightly 02:30
  opscheck  every 10 minutes
  auth      every 20 minutes, 07:00–19:40 on weekdays
```

Caddy runs with `network_mode: host` so it can bind 80/443 and reach the backend on `127.0.0.1:8000`. Every proxied
request therefore reaches FastAPI from `127.0.0.1`; the backend **must** start with
`--proxy-headers --forwarded-allow-ips 127.0.0.1` so `request.client.host` reflects the real caller. Without those
flags every proxied request appears to be loopback and bypasses `_require_loopback` on
`/api/agents/intelligence/ingest`, `/api/broker/sync` and `/api/broker/reconcile`.

## 2. Requirement review

| # | Requirement | How it is met | Residual caveat |
| --- | --- | --- | --- |
| 1 | FastAPI + React production dashboard | `deploy/backend/Dockerfile` (python:3.12-slim), `deploy/web/Dockerfile` (Vite build → Caddy). Production build verified locally: 246 kB JS + 14 kB CSS, 261 kB dist. | — |
| 2 | Persistent SQLite + scheduled backups | Bind mount `../data:/app/data`; `tradingdesk-backup.timer` runs `.backup` (WAL-safe), `PRAGMA integrity_check`, gzip, SHA-256, 30-day retention. | Offsite copy needs `rclone` + `RCLONE_REMOTE`, disabled by default. |
| 3 | Strategy A every 30 min after RTH candles | `python -m app.signal_runner` (existing CLI) fired at 10:01/10:31/…/16:01 ET. The runner rejects stale bars, dedupes per bar and no-ops on holidays. | Early-close days fire the full grid; runs after 13:01 correctly report stale/no-op. |
| 4 | US timezone, DST, holidays, early closes | systemd `America/New_York` calendar (systemd 255 on Ubuntu 24.04); `market_calendar.py` supplies holidays, early closes and the 15:55 ET entry cutoff. | — |
| 5 | Secure dashboard/backend | Caddy automatic TLS (Let's Encrypt), HTTP Basic Auth (bcrypt), TLS 1.2+, HSTS, no server header; backend bound to `127.0.0.1:8000`; ufw allows 22/80/443 only. | Requires a DNS A record. Basic auth assumes one operator. |
| 6 | Moomoo read-only auth + refresh | CLI token stored in an opaque file on a service-owned volume; `moomoo auth status` monitoring every 20 min; ops check alerts when `logged_in=false`. | The access token lasts 2 h; one refresh at expiry was observed, its trigger is unverified, and no unattended renewal can be guaranteed. A manual headless re-login (§7) may be needed. Vendor documentation does not cover refresh. |
| 7 | Qoder Cloud Agent integration without exposing credentials | Unchanged pull model: cloud output is ingested locally; no QCA credential or moomoo token is placed in the dashboard or image. | The VPS cannot call QCA today (QCA is exposed through the desktop MCP session). See §11 for the two options. |
| 8 | Monitoring | `opscheck.py` every 10 min: backend HTTP, moomoo session, safety invariants, 30m bar staleness (RTH), missed signal run, backup age, disk. JSON log + optional webhook; `OnFailure` alert unit. | No alert destination is configured by default. |
| 9 | Auto-restart after reboot | `restart: unless-stopped`, Docker enabled at boot, `tradingdesk.service` enabled, timers `Persistent=true`. | Verify with one planned reboot before cutover. |
| 10 | Deployment/rollback/recovery docs | This file. | — |

## 3. Resource estimate

Measured locally before writing this plan: backend process 117 MB RSS (Windows, idle, pandas loaded), data directory
21 MB, database 20 MB, production bundle 261 kB.

| Item | Estimate |
| --- | --- |
| Backend container | 200–300 MB RSS (pandas import dominates) |
| Caddy container | 40–60 MB |
| Docker daemon + containerd | 120–180 MB |
| Ubuntu 24.04 base + journald | 250–350 MB |
| **Steady-state total** | **≈ 0.8–1.0 GB of 4 GB** |
| Build peak (`pip`, `npm ci`, `vite`) | 2.5–3.5 GB → add 2 GB swap |
| CPU | < 1 % idle; 5–20 s burst every 30 min (bar refresh + pandas) |
| Disk, images | ≈ 1.0–1.4 GB (python + node + moomoo CLI, caddy) |
| Disk, database | 20 MB today; ≈ 40–60 MB by 2026-11-28 |
| Disk, backups | 30 × ~4–6 MB gz ≈ 150–180 MB |
| Disk, logs | capped at 3 × 10 MB per container |
| Free space on 40 GB | ≈ 35 GB — ample |

Conclusion: VPS-1 is oversized for this workload. The binding constraint is build-time RAM, solved by swap or by
building images elsewhere and `docker load`-ing them.

## 4. Decisions to confirm before approval

1. **Domain**: `desk.<your-domain>` A/AAAA record → VPS IPv4 (AAAA only if IPv6 works, otherwise remove it). Without a
   domain, choose a Tailscale-only or Caddy `tls internal` variant; the configs assume a public domain.
2. **Dashboard auth**: HTTP Basic with one operator account (recommended). Optional hardening: restrict Caddy to your
   IP range; if your IP is dynamic, leave it open with basic auth + fail2ban alternative.
3. **Cloud Agents**: Phase 1 runs without QCA on the VPS (local CLI data only). Decide later between the options in §11.
4. **Data seed**: restore a backup of the current local `trading.db` (keeps history and the broker reconciliation) or
   start fresh and re-import bars + broker sync. Recommended: seed.
5. **Alert channel**: none by default. Provide a webhook URL (Slack/ntfy/healthchecks) if you want push alerts.

## 5. Bootstrap (Ubuntu 24.04) — run only after approval

```bash
# 0) As root over SSH. Update and create a deploy user.
apt-get update && apt-get upgrade -y
adduser --disabled-password --gecos "" desk
usermod -aG sudo desk
install -d -m 700 -o desk -g desk /home/desk/.ssh
# paste your public key into /home/desk/.ssh/authorized_keys, then disable password auth (§8)

# 1) Packages: git, sqlite3, curl, ufw, and Docker from Docker's repo (not Ubuntu's docker.io).
apt-get install -y git sqlite3 curl ca-certificates gnupg ufw
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu noble stable" > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker

# 2) Swap (build-time safety on 2 vCores / 4 GB).
fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab

# 3) Time sync. Keep the system in UTC; every schedule states America/New_York explicitly.
timedatectl set-ntp true

# 4) Firewall: SSH + HTTP/HTTPS only. The backend port stays bound to loopback.
ufw default deny incoming && ufw default allow outgoing
ufw allow OpenSSH && ufw allow 80/tcp && ufw allow 443/tcp
ufw --force enable

# 5) Code and directories.
install -d -o desk -g desk /opt/tradingdesk
sudo -u desk git clone https://github.com/Bryantan65/moomoo-qoder-hackathon.git /opt/tradingdesk
install -d -o desk -g desk /opt/tradingdesk/data /opt/tradingdesk/deploy/secrets/moomoo
chmod 700 /opt/tradingdesk/deploy/secrets/moomoo
install -d -m 700 /etc/tradingdesk /var/backups/tradingdesk
install -d -m 750 /var/log/tradingdesk

# 6) Secrets: create deploy/.env from the template, then edit it on the server.
sudo -u desk cp /opt/tradingdesk/deploy/.env.example /opt/tradingdesk/deploy/.env
sudo -u desk chmod 600 /opt/tradingdesk/deploy/.env
#    DOMAIN=... ACME_EMAIL=... BASIC_AUTH_USER=...
#    BASIC_AUTH_HASH: docker run --rm caddy:2.8 caddy hash-password --plaintext '<password>'
```

Do **not** copy `.env` or `token.json` from Windows. Register and log the CLI in on the VPS (§7).

## 6. First build and start

```bash
cd /opt/tradingdesk/deploy
docker compose build          # ~5–10 min on 2 vCores; GitHub + npm reachable during build
docker compose up -d
docker compose ps
curl -fsS http://127.0.0.1:8000/api/health
curl -fsS --resolve "$(grep '^DOMAIN=' .env | cut -d= -f2):443:127.0.0.1" \
     "https://$(grep '^DOMAIN=' .env | cut -d= -f2)/healthz"   # TLS + Caddy path
```

Then open `https://<domain>/` and sign in with the basic-auth credentials. Confirm: PAPER EQUITY comes from
`moomoo-broker-sync` after the first broker sync, Execution Desk shows delivery disabled, and the top bar shows
`CONTROL LOCKED` / `ORDERS DISABLED`.

Market data on a fresh DB:

```bash
curl -fsS -X POST http://127.0.0.1:8000/api/data/import -H 'Content-Type: application/json' \
     -d '{"timeframes":["1d","30m"],"intraday_pages":30}'
curl -fsS -X POST http://127.0.0.1:8000/api/broker/sync      # read-only
```

If seeding from the current desktop DB: stop the desktop backend, `sqlite3 data/trading.db ".backup 'seed.db'"`, copy
`seed.db` to `/opt/tradingdesk/data/trading.db` (owner `1000:1000`, mode 600) **before** the first
`docker compose up`, then verify `/api/overview` shows the expected history.

## 7. Moomoo CLI on a headless VPS

The CLI is `@moomoo/moomoo-cli@0.5.0`; its Linux installer defaults to a musl build, so the image forces
`MOOMOO_CLI_LIBC=glibc`. The expected token/config location is `$HOME/.moomoo` (mounted from `deploy/secrets/moomoo` as
`/home/desk/.moomoo`, with `HOME=/home/desk`); this is inferred from the binary's `os.UserHomeDir` use, not verified on
Linux (see Open facts).

```bash
# One-time client registration on the VPS (writes local config; no token printed).
cd /opt/tradingdesk/deploy
docker compose run --rm backend moomoo auth register

# OAuth login: the CLI listens on 127.0.0.1:18888 for the callback.
# A) On your laptop: forward the callback port to the VPS.
ssh -N -L 18888:127.0.0.1:18888 desk@<vps-ip>
# B) On the VPS: run the login and open the printed URL on your laptop.
docker compose run --rm -p 127.0.0.1:18888:18888 backend moomoo auth login --no-browser

# Verify (no token contents are printed).
docker compose exec -T backend moomoo auth status --format json
docker compose exec -T backend moomoo quote US.SPY --format json | head -c 300
```

Refresh reality: the access token lasts 2 hours per issuance and one successful refresh was observed at 22:21:29 SGT on
2026-11-17 (expiry extended 7200 s, `logged_in_at` unchanged). `tradingdesk-auth.timer` runs a read-only
`moomoo auth status` every 20 minutes during extended hours; a status call on a still-valid token did **not** extend the
expiry in our observation, so treat the timer as monitoring, not as a guaranteed keepalive. `opscheck` turns
`logged_in=false` into an alert. If the refresh chain expires, re-run the login above; there is no unattended
credential renewal that can be guaranteed. Never copy or print `token.json`, and never mount it into the web container.

## 8. TLS, authentication, SSH

- Caddy obtains and renews certificates automatically (needs ports 80/443 and a resolvable DNS name).
- **Proxy headers are mandatory.** Behind Caddy every request connects from `127.0.0.1`, so run uvicorn with
  `--proxy-headers --forwarded-allow-ips 127.0.0.1` (adapt the container CMD or the native service command). Without
  them the backend treats every caller as loopback and the loopback-only ingest and broker-sync guards accept remote
  requests through the proxy.
- Passwords are not stored by the app: the browser sends Basic Auth to Caddy; Caddy holds only a bcrypt hash in
  `deploy/.env` (`chmod 600`). The FastAPI operator token (`CONTROL_TOKEN`) stays empty, so operator-only endpoints
  keep answering 503.
- SSH: key-only (`PasswordAuthentication no`, `PermitRootLogin no`), optionally `ufw limit OpenSSH`, fail2ban optional.
- Optional: restrict `basic_auth` to a fixed IP range in `Caddyfile` if your address is stable.

## 9. systemd units

```bash
cp /opt/tradingdesk/deploy/systemd/*.service /opt/tradingdesk/deploy/systemd/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now tradingdesk.service
systemctl enable --now tradingdesk-signals.timer tradingdesk-backup.timer \
                      tradingdesk-opscheck.timer tradingdesk-auth.timer
systemctl list-timers --all | grep tradingdesk
systemctl status tradingdesk.service
```

Signals run in a one-off container (`docker compose run --rm -T --no-deps backend python -m app.signal_runner`), so a
backend restart cannot swallow a bar. The runner's own lock, per-bar idempotency and stale rejection prevent double
evaluation. `OnFailure=tradingdesk-alert@…` posts to `ALERT_WEBHOOK_URL` if set in `/etc/tradingdesk/alert.env`.

## 10. Backups, restore, monitoring

- Backups: `/var/backups/tradingdesk/trading-<UTC>.db.gz` + `.sha256`, 30 kept. Verify manually once:
  `sqlite3 /var/backups/tradingdesk/<file>.db.gz` is not valid; decompress to a temp file first.
- Restore: `deploy/scripts/restore.sh <file.db.gz>` (asks for `RESTORE`, verifies SHA-256 and integrity, stops the
  backend and signal timer, keeps the previous file as `trading.db.pre-restore.<stamp>`, restarts, waits for health).
- Restore drill before cutover: restore the newest backup into a scratch directory and run `PRAGMA integrity_check`.
- Offsite: `RCLONE_REMOTE=remote:tradingdesk-backups` in `/etc/tradingdesk/alert.env` plus `rclone config`. Backups
  contain account history, not credentials; `deploy/.env` and `token.json` are **not** backed up.
- Monitoring: `journalctl -u tradingdesk-opscheck -n 50`, `/var/log/tradingdesk/opscheck.jsonl`. A `critical` result
  exits 1 (visible as a failed unit); `warning` results exit 0 and are logged only.
- Suggested external check: an uptime service hitting `https://<domain>/healthz` (unauthenticated, returns `ok`).

## 11. Qoder Cloud Agents

Current design is pull-based and stays that way: cloud sessions cannot reach a private host (`allowed_hosts: []`), and
the local ingest endpoint accepts loopback callers only. On the VPS this means:

- **Phase 1 (this plan)**: Strategy A runs on local moomoo CLI data; the dashboard, broker reconciliation and monitoring
  are autonomous. The Market Intelligence cloud agent remains optional enrichment that you trigger from the desktop.
- **Option A (recommended next)**: add a dedicated `INGEST_TOKEN` and a Caddy route so the desktop can push a cloud
  run's JSON to the VPS over HTTPS. Small backend change, no QCA credential on the server, token server-side only.
- **Option B**: if Qoder provides a server-side credential/API key for Cloud Agents (not confirmed for this
  workspace), run a puller timer on the VPS with that credential in `/etc/tradingdesk/qca.env`; outbound-only.

Neither option is implemented. No Qoder or moomoo credential is present in any image, compose file, unit or frontend.

## 12. Rollback and recovery

**Rollback (code/config)**

```bash
cd /opt/tradingdesk
git -C . log --oneline -3              # note the current and target commits
sudo -u desk git checkout <previous-sha>
cd deploy && docker compose build && docker compose up -d
curl -fsS http://127.0.0.1:8000/api/health
```

**Rollback (data)**

`deploy/scripts/restore.sh /var/backups/tradingdesk/<previous>.db.gz` — previous live DB is preserved next to it.

**Recovery after reboot** (expected path)

1. `systemctl status docker tradingdesk` — both enabled.
2. `docker compose ps` — backend healthy, web healthy.
3. `systemctl list-timers tradingdesk-*` — next signal/backup/opscheck times present.
4. `curl -fsS http://127.0.0.1:8000/api/health` and the dashboard.
5. If a signal window was missed while down, `Persistent=true` fires it once at boot; the runner evaluates freshness,
   so a stale bar is rejected rather than recorded late.

**Recovery after total VPS loss**

1. Rebuild per §5–§9 on a fresh Ubuntu 24.04 host (≈ 30 min including image build).
2. Re-create `deploy/.env` from your password manager and re-run the CLI login (§7).
3. Restore the newest offsite backup with `restore.sh`.
4. Re-point DNS, verify `/healthz`, `/api/health`, Overview equity and the next timer fires.

## 13. What stays disabled

- No order submission path: `allow_order_submission=false`, `automation_enabled=false`, `delivery_enabled=false`,
  `mode=dry_run`; the image contains no order-routing command (the CLI guard rejects every `sim` write subcommand).
- `CONTROL_TOKEN` empty → operator endpoints stay locked (503) even for the authenticated dashboard user.
- No recurring Qoder Cloud schedule; no paid deployment is created by this plan.
- `opscheck` fails loudly if any of those invariants is ever flipped.

## 14. Approval checklist

Before I touch the VPS I need:

- [ ] Domain name (or decision to use Tailscale/internal TLS)
- [ ] Confirmation to create `deploy/.env` on the server and set the dashboard password
- [ ] Decision on seeding the local `trading.db` vs starting fresh
- [ ] Agreement to install Docker from Docker's apt repository and enable ufw
- [ ] Whether to add a 2 GB swap file
- [ ] Optional alert webhook URL
- [ ] Confirmation that the VPS is not running anything else that needs ports 80/443

After approval I will: bootstrap packages and firewall → clone and build → create secrets → headless CLI login →
seed/import data → run a manual signal and broker sync → verify dashboard in a browser → enable timers → test one
reboot → report back. Any step that would enable order delivery or a paid cloud schedule remains out of scope until
separately approved.
