# Masking App — Runbook

Quick reference for running, updating and troubleshooting the app with Docker.
(The full explanation of how masking works is in [README.md](README.md).)

Run every command from the project folder:

```bash
cd /home/mohan/cvs-masking-app/cvs-masking-app
```

| Thing | Value |
|---|---|
| Compose service name | `masking` |
| Container name | `cvs-masking-app-masking-1` |
| Image | `medmax-masking-app:latest` |
| Port | `8100` → `http://<this-server>:8100` |
| Data volume | `cvs-masking-app_masking-data` (uploads + SQLite, mounted at `/data`) |
| Settings file | `.env` (never committed — it holds the secret and is in `.gitignore`) |

---

## 1. After a new implementation — what do I run?

The code is **copied into the Docker image at build time**, so editing files on
disk does nothing to the running container until you rebuild.

| What changed | Command |
|---|---|
| `backend/`, `masking_core/`, `frontend/`, `requirements.txt`, `Dockerfile` | `docker compose up -d --build` |
| Only `.env` | `docker compose up -d` |
| Nothing — just restart | `docker compose restart` |

> `docker compose restart` does **not** re-read `.env`. After editing `.env`
> use `docker compose up -d` so the container is recreated with the new values.

### Standard deploy steps

```bash
# 1. (optional) back up the data first — see section 4
# 2. rebuild and restart
docker compose up -d --build

# 3. watch it start — wait for: "Uvicorn running on http://0.0.0.0:8100"
docker compose logs -f
#    (Ctrl+C stops watching; the app keeps running)

# 4. confirm it is healthy
docker compose ps
curl -s http://localhost:8100/api/config
```

Then **hard-refresh the browser** (Ctrl+Shift+R) so it loads the new React bundle.

### Adding a package

- Python: add it to `requirements.txt`, then rebuild.
- JavaScript: `cd frontend && npm install --legacy-peer-deps <pkg>`, and commit
  both `package.json` and `package-lock.json` (the image uses `npm ci`, which
  fails if the lock file is out of date). Then rebuild.

---

## 2. Day-to-day commands

```bash
docker compose ps                    # is it running / healthy?
docker compose logs -f               # follow logs (Ctrl+C to stop watching)
docker compose logs --tail=100       # last 100 lines
docker compose logs --since=10m      # last 10 minutes

docker compose stop                  # stop, keep container
docker compose start                 # start again
docker compose restart               # restart (does NOT re-read .env)
docker compose up -d                 # create/update container (re-reads .env)
docker compose up -d --build         # rebuild image, then create/update
docker compose up -d --build --force-recreate   # force a fresh container

docker compose exec masking sh       # shell inside the running container
docker compose exec masking python -c "print('hi')"
```

Build from scratch (ignore cached layers) if something looks stale:

```bash
docker compose build --no-cache
docker compose up -d
```

---

## 3. Run without Docker (development, hot reload)

Stop the container first (or use another port) — both use 8100.

```bash
docker compose stop

# one-time setup
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cd frontend && npm install --legacy-peer-deps && cd ..

# terminal 1 — API (auto-reloads on code change)
source .venv/bin/activate
uvicorn backend.main:app --port 8100 --reload

# terminal 2 — UI with hot reload on http://localhost:5175
cd frontend && npm run dev
```

When it works, go back to Docker and deploy:

```bash
docker compose up -d --build
```

---

## 4. Data: backup, restore, retention

Uploads (originals + masked PDFs) and the SQLite database live in the
`masking-data` volume. **They survive rebuilds and restarts.** Files are deleted
automatically after `MG_RETENTION_DAYS` (default 30).

```bash
# Back up the volume to ./masking-data-backup.tgz
docker run --rm -v cvs-masking-app_masking-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/masking-data-backup.tgz -C /data .

# Restore it (overwrites current contents — stop the app first)
docker compose stop
docker run --rm -v cvs-masking-app_masking-data:/data -v "$PWD":/backup alpine \
  sh -c "cd /data && tar xzf /backup/masking-data-backup.tgz"
docker compose start

# See what is inside
docker compose exec masking ls -la /data
docker volume inspect cvs-masking-app_masking-data
```

> The backup contains **patient data**. Keep it on this server, don't commit it
> and don't send it anywhere.

### Dangerous commands — read before using

| Command | Effect |
|---|---|
| `docker compose down` | Removes the container. **Data is kept.** Fine. |
| `docker compose down -v` | Removes the container **and deletes the data volume**. All uploads + SQLite are lost. |
| `docker volume rm cvs-masking-app_masking-data` | Deletes all data. |
| `docker system prune -a --volumes` | Deletes unused images/volumes on the **whole server**, including other projects. Don't. |

---

## 5. Settings (`.env`)

Copy `.env.example` to `.env` the first time. After editing, run
`docker compose up -d`.

| Setting | Meaning |
|---|---|
| `MG_MAIN_API_URL` | Main portal API **as reached from this server** |
| `MG_MAIN_APP_URL` | Main portal web address (the "Back to main portal" link) |
| `MG_APP_KEY` | Shared secret = `MASKING_APP_SECRET` in the main portal's `.env` |
| `MG_COOKIE_SECURE` | `true` when served over HTTPS, `false` for plain `http://` |
| `MG_RETENTION_DAYS` | Days to keep files (default 30) |
| `MG_MAX_UPLOAD_MB` | Max upload size (default 40) |
| `MG_TEST_MODE` | `true` = no portal, no login, nothing is sent |

Each key should appear **once**. If a key is repeated, the later line wins —
remove the older one to avoid confusion.

---

## 6. Troubleshooting

| Symptom | What to check / do |
|---|---|
| Change doesn't show up | You didn't rebuild → `docker compose up -d --build`, then Ctrl+Shift+R |
| `.env` change ignored | You used `restart` → use `docker compose up -d` |
| Container keeps restarting | `docker compose logs --tail=100` — look for a Python traceback |
| `docker compose ps` says `unhealthy` | `docker compose logs --tail=100`; test `curl http://localhost:8100/api/config` |
| Port 8100 already in use | Dev server still running (`ss -ltnp \| grep 8100`), or stop it |
| Build fails at `npm ci` | `package.json` and `package-lock.json` are out of sync — run `npm install --legacy-peer-deps` in `frontend/` and commit both |
| Login from main portal fails | Check the connection (below); `MG_APP_KEY` must equal `MASKING_APP_SECRET` |
| Logged out after a minute | Session is re-checked with the main portal every ≤60 s; user logged out / deactivated / lost upload permission there |
| Cookie not kept | `MG_COOKIE_SECURE=true` only works over HTTPS; use `false` for plain `http://` |
| Disk filling up | Lower `MG_RETENTION_DAYS`; `docker system df`; `docker image prune` removes old unused images |

### Check the connection to the main portal

```bash
set -a; source .env; set +a
curl -i -X POST "$MG_MAIN_API_URL/masking/redeem" \
  -H "X-Masking-App-Key: $MG_APP_KEY" -H "Content-Type: application/json" \
  -d '{"ticket":"test"}'
```

| Answer | Meaning |
|---|---|
| `401` "This upload link has expired" | OK — reachable, secret correct, feature on |
| `401` "Invalid masking app key" | Secrets differ between the two `.env` files |
| `404` "not enabled" | `MASKING_AT_SOURCE` is off or the secret is empty on the main portal |
| connection refused / timeout | Network, firewall or wrong `MG_MAIN_API_URL` |

---

## 7. Checklist after every deploy

- [ ] `docker compose ps` shows `Up ... (healthy)`
- [ ] `docker compose logs --tail=50` has no errors
- [ ] `curl http://localhost:8100/api/config` returns JSON
- [ ] Browser hard-refreshed (Ctrl+Shift+R)
- [ ] Full journey works: main portal → **Upload** → masking app opens → upload a PDF → masked preview looks right → **Send** → sheet appears in the main portal as *Processing*
- [ ] Changes committed to git
