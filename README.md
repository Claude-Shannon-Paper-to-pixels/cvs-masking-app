# MedMax Masking Application

Runs on a **hospital's own server**. It blacks out patient details on charge
sheets **before** anything leaves the hospital. Only the masked PDF and the
patient's MRN are sent to the MedMax main portal.

It is a standalone application: its own code, its own masking engine
(`masking_core/`), its own small database (SQLite) and its own Docker image. It
does not need the main portal's code to run.

```
masking-app/
  backend/       web server: login hand-over, uploads, send   (FastAPI)
  masking_core/  the masking engine — 100% local, no network  (RapidOCR + PyMuPDF)
  frontend/      the screens staff use                         (React)
  Dockerfile, docker-compose.yml, requirements.txt, .env.example
```

## How a document is masked (`masking_core/`)

1. **Straighten** (`rotation.py`) — a sideways or upside-down scan is turned upright.
2. **Find the patient label** (`pii_extractor.py`, local OCR in `ocr_engine.py`) —
   looks on every page for labels such as `NAME:`, `MRN:`, `IC NO:`, `ADM NO:`,
   `DOB:`, `ADDRESS:`, `WARD:`, `AGE/GENDER:` (`pii_profiles.py`), including
   common OCR misreads and the hospital's own wordings (e.g. `NAMA PESAKIT`).
3. **Remove it permanently** (`pdf_masker.py`) — the area is truly deleted from
   the PDF, not just covered with a black box.
4. **Double-check** — the masked PDF is read again; if a name / IC / MRN / admission
   number is still readable the document is **blocked** and cannot be sent.
5. **Staff check** — staff see the masked preview, can black out any extra area
   by hand (it is then re-masked and re-checked), and confirm the MRN.

### Submitting several documents together

Upload as many PDFs as needed; they all appear under **Recent Files** (this visit
only). Tick the ones to send — or **Select all** — check each MRN, then press
**Submit N documents**. Each document is still its own charge sheet with its own
MRN, masked PDF and file hash (one `POST /masking/upload` each, one after another).

- At most **20 documents per submit** (`MAX_BATCH` in `frontend/src/shared.js`);
  the portal extracts one document at a time, so bigger batches only queue up.
- A rejected (400) or duplicate (409) document never stops the others.
- The batch **stops** on a 401 (upload session ended — reopen Upload from the main
  portal) or a 503 (portal unreachable), because every further send would fail too.
  Documents not yet sent stay ticked.
- A summary lists the result for every document tried. The button stays disabled
  until every ticked document has a valid MRN.

Light/dark mode is switched from the avatar menu (top right).

## What is sent, what is kept

| | |
|---|---|
| Sent to the main portal | the **masked** PDF, the MRN, a fingerprint (SHA-256) of the original file, the file name |
| Never sent | the original PDF, names, IC numbers, addresses, … |
| Kept on this server | originals + masked copies for `MG_RETENTION_DAYS` (default 30), then deleted automatically |
| Logs | never contain patient values (only which fields were found) |

## Single login with the main portal

Staff never log in here. In the main portal they click **Upload**:

```
main portal  Upload ─► POST /masking/launch ─► https://<this app>/launch?ticket=…   (ticket: 60 s, one use)
this server  /launch ─► POST <main>/masking/redeem   (X-Masking-App-Key)  ─► session cookie
this server  every ≤60 s ─► GET <main>/masking/session   (still logged in? allowed to upload?)
this server  Send ─► POST <main>/masking/upload   (Bearer upload token) ─► charge sheet
```

The portal shows this app **inside its Upload page** (an iframe). This app reports
its status to the portal (`frontend/src/embed.js`), which shows a friendly message
if it isn't running or the user isn't signed in. Only the portal at
`MG_MAIN_APP_URL` may embed it, so that must be the exact address staff use. Both
apps must be on the same site (same host name, or subdomains of one domain, both
HTTPS), otherwise browsers hold back the session cookie inside the frame; staff can
then use **Open in full page**. Update the portal and this app together.

Only this server calls the main portal; the main portal never calls this server.
Logging out of the main portal, being deactivated or losing upload permission
ends the session here within ~60 s.

## Settings (`.env`, see `.env.example`)

| Setting | Meaning |
|---|---|
| `MG_MAIN_API_URL` | main portal API **as reached from this server** |
| `MG_MAIN_APP_URL` | main portal web address (for "Back to main portal") |
| `MG_APP_KEY` | shared secret = `MASKING_APP_SECRET` in the main portal's `.env` |
| `MG_COOKIE_SECURE` | `true` once served over HTTPS |
| `MG_RETENTION_DAYS` | days to keep files (default 30) |
| `MG_TEST_MODE` | `true` = no portal, no login, nothing sent (see below) |
| `MG_EXTRA_PII_LABELS` | test mode only: extra label wordings, JSON |

Main portal `.env`:
```
MASKING_AT_SOURCE=true
MASKING_APP_SECRET=<same secret>
MASKING_APP_URL=https://<this app>      # what the BROWSER opens
```

## Run with Docker (recommended)

```bash
cp .env.example .env        # fill it in
docker compose up -d --build
docker compose logs -f      # should end with "Uvicorn running on http://0.0.0.0:8100"
```

The OCR models are downloaded while building the image, so the server needs no
internet afterwards. Uploads + SQLite live in the `masking-data` volume.
For real use put HTTPS in front (nginx / Caddy) and set `MG_COOKIE_SECURE=true`.

## Run without Docker (development)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn backend.main:app --port 8100                    # API, from this folder
cd frontend && npm install --legacy-peer-deps && npm run dev   # UI on :5175 (proxies /api to :8100)
```

After `npm run build` the API serves `frontend/dist` itself, so production needs
only the :8100 server.

## Test mode — let a hospital check the masking

```
MG_TEST_MODE=true
MG_EXTRA_PII_LABELS={"name": ["NAMA PESAKIT"]}     # optional
```

No main portal and no login. Upload PDFs (or phone photos), see what was found
and blacked out, and **Download masked PDF** to inspect it. **Send** is disabled —
nothing leaves the server.

## Checking the connection to the main portal

From this server (or `docker compose exec masking python -c "…"`):

```bash
curl -i -X POST "$MG_MAIN_API_URL/masking/redeem" \
  -H "X-Masking-App-Key: $MG_APP_KEY" -H "Content-Type: application/json" -d '{"ticket":"test"}'
```

| Answer | Meaning |
|---|---|
| `401` "This upload link has expired" | ✅ reachable, secret correct, feature on |
| `401` "Invalid masking app key" | ❌ secrets differ |
| `404` "not enabled" | ❌ `MASKING_AT_SOURCE` off / secret empty on the main portal |
| connection refused / timeout | ❌ network, firewall or wrong URL |

Then the full journey: log in to the main portal as an approver → **Upload** →
masking app opens with your name → upload → Send → the sheet appears in the main
portal as *Processing* (upload source `masking_app`).
