# IT Asset & Repair Platform

Self-hosted replacement for the Google Sheets backend the existing PowerShell
collector wrote to. Runs on **TrueNAS SCALE** (or any Docker host) and gives
IT a clean web dashboard for **assets** (in the FIX-2025 22-column format) and
**repair tickets** (modelled on form F-IT-01). Phase 3 will add a Telegram
bot for employees to submit and follow up on tickets.

## Layout

```
platform/
  backend/                  # FastAPI app
    Dockerfile
    requirements.txt
    seed.py                 # creates demo staff
    import_xlsx.py          # one-shot import of the existing Excel inventory
    app/
      main.py               # entry point + auth middleware
      config.py             # env-driven settings
      database.py
      models.py             # Asset / Ticket / Staff / Reporter / ...
      assignment.py         # round-robin + self-pull intake engine
      auth.py               # session login + API token helpers
      util.py               # date parsing (Thai-aware), ticket code gen
      routers/
        legacy.py           # /exec — Apps Script-compatible endpoint
        web.py              # the dashboard (Jinja2 templates)
      templates/            # Bootstrap 5 + Sarabun
      static/app.css
  docker-compose.yml        # postgres + app
  .env.example
```

## Local dev (Windows / SQLite, no Docker)

```powershell
cd platform\backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# Defaults to sqlite:///./itasset.db -- no postgres needed.
# Override admin password and API token before the first run if you like:
$env:ADMIN_PASSWORD = "admin"
$env:API_TOKEN = "some-long-random-string"

python seed.py                                  # demo staff
python import_xlsx.py ..\..\docs                # load existing inventory

uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Browse to <http://localhost:8000> (login `admin` / `admin` by default).

## TrueNAS SCALE deploy (Docker Compose)

1. SSH into TrueNAS (or use Apps → Custom App / Dockge / Portainer). Copy
   the `platform/` folder onto an SMB-shared dataset, e.g.
   `/mnt/tank/apps/itasset/`.
2. Make `.env`:
   ```
   cp .env.example .env
   nano .env       # set API_TOKEN, ADMIN_PASSWORD, SESSION_SECRET, POSTGRES_PASSWORD
   ```
3. Start the stack:
   ```
   docker compose up -d
   docker compose logs -f app
   ```
4. Open `http://<truenas-ip>:8000` and log in.
5. (One-time) import the existing inventory:
   ```
   docker compose exec app python import_xlsx.py /docs
   docker compose exec app python seed.py
   ```
6. (Optional) put it behind the TrueNAS reverse-proxy app or a Caddy/Traefik
   container if you want HTTPS on the LAN.

### Backups

Snapshot the dataset that holds `./data/pgdata`, or schedule a `pg_dump`:
```
docker compose exec db pg_dump -U itasset itasset > backups/itasset-$(date +%F).sql
```

## Point the PowerShell collector at it

The new `/exec` endpoint is wire-compatible with the previous Google Apps
Script Web App, so the only change on the client is the URL.

Edit `client/config.json`:
```json
{
  "webAppUrl": "http://<truenas-ip>:8000/exec",
  "token": "<same value as API_TOKEN in platform/.env>",
  "defaultEmailDomain": "baethai.com"
}
```

Rebuild with `client/build.ps1` (the token + URL get embedded into the
`.exe`) and redistribute.

## What ships now (Phase 1 + 2)

- ✅ Asset inventory in the FIX-2025 layout (22 columns) + auto-collected
  fields from the PowerShell client (mainboard / BIOS / GPU / activation).
- ✅ Repair ticket workflow modelled on form F-IT-01 — branch (Fac.1/Fac.2),
  category (Network / Hardware / Software / Other), priority + due date,
  resolution, result (resolved / break down), verified-by.
- ✅ Two intake modes: **round-robin** and **self-pull**, toggleable in
  Settings. A supervisor can reassign any ticket regardless of mode.
- ✅ Apps Script-compatible `/exec` endpoint (zero-friction client migration).
- ✅ One-click Excel export in the FIX-2025 column order.
- ✅ Importer for the user's existing `docs/*.xlsx` inventory.

## What's next (Phase 3)

Telegram bot using **long-polling** (no public HTTPS / port-forwarding
needed). Planned commands:

- Employees: `/start` to register (mandatory before reporting), `/newticket`
  (the bot auto-fills Brand/Model/Serial from the registered device),
  `/mytickets`, `/status RT-xxxx`.
- Admins: notifications on intake, inline **รับงาน** button for self-pull,
  status update buttons, `/queue`, `/mywork`.
- Supervisor: `/assign RT-xxxx @admin`, `/mode roundrobin|selfpull`.
