# Native VPS deployment (as deployed)

These are the exact files running on the OVH VPS (Ubuntu 24.04) since 2026-11-17: systemd + Python 3.12 venv behind the
host's existing Caddy 2.6.2, no Docker. The Docker files in `deploy/` are kept for reference only.

| Path on host | Source here |
| --- | --- |
| `/etc/systemd/system/trading-desk-*` | `systemd/` |
| `/opt/trading-desk/bin/*` | `bin/` |
| site block appended to `/etc/caddy/Caddyfile` | `caddy/desk.Caddyfile` (hash is a placeholder) |
| `/etc/trading-desk/desk.env` (root:trading-desk 0640) | `desk.env.example` (control token generated on host) |

Layout: code `/opt/trading-desk/app` (git checkout of `main`, read-only to the service), venv `/opt/trading-desk/venv`,
Node + `@moomoo/moomoo-cli` 0.5.0 in `/opt/trading-desk/runtime`, state `/var/lib/trading-desk` (SQLite WAL and
`$HOME/.moomoo`), backups `/var/backups/trading-desk`, web root `/srv/trading-desk/www`, user `trading-desk` (nologin).

## Units

| Unit | Schedule | Notes |
| --- | --- | --- |
| `trading-desk-api` | always | uvicorn, 1 worker, 127.0.0.1:8000. `--proxy-headers --forwarded-allow-ips 127.0.0.1` is **required**: without it every request through Caddy looks like loopback and bypasses `_require_loopback`. |
| `trading-desk-signal.timer` | 10:01..16:01 ET, :01/:31 | `ExecCondition=rth-bar-gate.py` uses `market_calendar`: skips weekends, holidays, slots after a 13:00 early close, years missing from the calendar. `Persistent=false`. |
| `trading-desk-auth.timer` | every 20 min, 24/7 | read-only `moomoo auth status`; logs status/expiry/permissions only. Access tokens last 2 h. |
| `trading-desk-broker-sync.timer` | 09:20..16:50 ET at :20/:50, 20:15 ET | loopback `POST /api/broker/sync` (read-only observation tables). |
| `trading-desk-backup.timer` | 12:45 ET weekdays, 20:30 ET daily | SQLite backup API, `integrity_check`, gzip, sha256, keep 30. |
| `trading-desk-opscheck.timer` | every 10 min | `deploy/scripts/opscheck.py`. |
| `trading-desk-alert@` | OnFailure | posts only if `ALERT_WEBHOOK_URL` is set in `/etc/trading-desk/alert.env`. |

Every unit that touches the app runs `assert-safe-flags` first. It refuses to start unless `MOOMOO_ALLOW_ORDERS` and
`EXECUTION_AUTOMATION` are false, `EXECUTION_AGENT_TOKEN` is empty, the account is 5829922, and `config/trading.json`
has `allow_order_submission=false`, `automation_enabled=false`, `mode=dry_run`, `require_human_approval=true`.

## Update procedure

```bash
cd /opt/trading-desk/app && git pull --ff-only origin main
(cd backend && TRADING_DB_PATH=$(mktemp -d)/t.db /opt/trading-desk/venv/bin/python -m pytest tests -q)
(cd frontend && npm ci && npm run build && rsync -a --delete dist/ /srv/trading-desk/www/ && rm -rf node_modules dist)
sudo systemctl restart trading-desk-api
```

Caddy changes: edit, `caddy validate`, then `sudo systemctl reload caddy` (graceful; never restart, never `admin off`:
the host also serves another site).

## moomoo login (headless)

```bash
# laptop: ssh -N -L 18888:127.0.0.1:18888 ubuntu@<vps>
sudo -u trading-desk env HOME=/var/lib/trading-desk PATH=/opt/trading-desk/runtime/bin:/usr/bin:/bin moomoo auth login --no-browser
```

Grant quote scope only. There is no system keyring, so the CLI encrypts the token with a key derived from the hostname
and username; the file is readable only by `trading-desk`.
