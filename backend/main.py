"""
Masking Application — runs on the HOSPITAL's server.
=====================================================
Staff never log in here: the main app's Upload button sends them to
/launch?ticket=…, which this server redeems with the main API (server-to-server,
X-Masking-App-Key) for a short-lived upload-only token. From then on:

  upload PDFs / phone photos → mask locally (masker.py) → staff check the masked
  preview + MRN → send ONLY the masked PDF + MRN to the main app.

Originals never leave this server and are deleted after RETENTION_DAYS.

MG_TEST_MODE=true: no main portal, no login, Send is disabled — for a hospital
to try the masking on its own PDFs.

Run (from the masking-app folder):
    uvicorn backend.main:app --port 8100
"""

import asyncio
import hashlib
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import Cookie, Depends, FastAPI, File, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend import store
from backend.config import get_settings
from backend.masker import clean_mrn, run_masking, work_path

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("masking_gateway")

COOKIE = "mg_session"
# One masking job at a time: OCR is CPU-heavy and the engine is a singleton.
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="masker")


# ── Main-app API (server-to-server) ──────────────────────────────────────────

def _main(path: str) -> str:
    return get_settings().MAIN_API_URL.rstrip("/") + path


def _headers(token: str | None = None) -> dict:
    h = {"X-Masking-App-Key": get_settings().APP_KEY}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _detail(resp: httpx.Response) -> str:
    try:
        d = resp.json().get("detail")
        if isinstance(d, dict):
            return d.get("message") or str(d)
        return str(d)
    except Exception:  # noqa: BLE001
        return f"HTTP {resp.status_code}"


# ── Session ──────────────────────────────────────────────────────────────────

_TEST_USER = {
    "id": "test-user", "email": "", "full_name": "Test user",
    "department": "test", "department_label": "Test mode",
}


async def current(mg_session: str | None = Cookie(default=None)) -> dict:
    """The signed-in user's session; re-validated with the main app every
    SESSION_CHECK_SECONDS (so a main-app logout / deactivation ends it).
    In test mode everyone is the same local test user and nothing is checked."""
    s = get_settings()
    if s.TEST_MODE:
        return {"id": "test", "token": None, "user": _TEST_USER,
                "labels": s.extra_pii_labels(), "checked_at": time.time()}
    if not mg_session:
        raise HTTPException(status_code=401, detail="Not signed in")
    sess = store.get_session(mg_session)
    if not sess:
        raise HTTPException(status_code=401, detail="Not signed in")
    if time.time() - sess["checked_at"] >= get_settings().SESSION_CHECK_SECONDS:
        try:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.get(_main("/masking/session"), headers=_headers(sess["token"]))
        except httpx.HTTPError:
            raise HTTPException(status_code=503, detail="Main portal is not reachable — try again shortly")
        if r.status_code in (401, 403):
            store.delete_session(mg_session)
            raise HTTPException(status_code=401, detail=_detail(r))
        if r.status_code != 200:
            raise HTTPException(status_code=503, detail="Main portal is not reachable — try again shortly")
        body = r.json()
        store.refresh_session(mg_session, body["token"], body["user"], body.get("pii_labels") or {})
        sess = store.get_session(mg_session)
    return sess


def _own_dept(sess: dict, upload_id: str) -> dict:
    """Uploads are visible to staff of the uploader's department only."""
    u = store.get_upload(upload_id)
    if not u or u["department"] != sess["user"]["department"]:
        raise HTTPException(status_code=404, detail="Upload not found")
    return u


def _public(u: dict, sess: dict) -> dict:
    return {
        "id": u["id"],
        "batch_id": u["batch_id"],
        "file_name": u["file_name"],
        "status": u["status"],
        "message": u["message"],
        "note": u.get("note"),
        "page_count": u["page_count"],
        "fields_found": u["fields_found"],
        "mrn_detected": u["mrn_detected"],
        "mrn": u["mrn"],
        "extra_boxes": u["extra_boxes"],
        "sheet_id": u["sheet_id"],
        "user_name": u["user_name"],
        "mine": u["user_id"] == sess["user"]["id"],
        "created_at": u["created_at"],
        "sent_at": u["sent_at"],
        "purged": u["purged_at"] is not None,
    }


# ── App ──────────────────────────────────────────────────────────────────────

def _purge_expired() -> int:
    cutoff = time.time() - get_settings().RETENTION_DAYS * 86400
    n = 0
    for u in store.expired_uploads(cutoff):
        for p in (u["original_path"], u["masked_path"],
                  u["original_path"] and work_path(u)):
            if p and os.path.exists(p):
                try:
                    os.unlink(p)
                except OSError:
                    pass
        store.update_upload(u["id"], purged_at=time.time())
        n += 1
    return n


async def _retention_loop():
    while True:
        try:
            n = await asyncio.to_thread(_purge_expired)
            if n:
                logger.info("retention: deleted files of %d upload(s)", n)
        except Exception:  # noqa: BLE001
            logger.exception("retention sweep failed")
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    if s.OCR_MODEL_DIR:
        os.environ.setdefault("MG_OCR_MODEL_DIR", s.OCR_MODEL_DIR)
    if s.TEST_MODE:
        logger.warning("TEST MODE — no main portal, no login, nothing is ever sent")
    elif not s.APP_KEY:
        logger.warning("MG_APP_KEY is not set — the main app will reject every call")
    # A restart interrupts in-flight jobs: re-run masking, return sends to retry.
    for u in store.stuck_masking():
        if u["status"] == "sending":
            store.update_upload(u["id"], status="send_failed", send_unknown=1,
                                message="Sending was interrupted — check the main portal, then retry if needed.")
        else:
            _pool.submit(run_masking, u["id"])
    task = asyncio.create_task(_retention_loop())
    yield
    task.cancel()


app = FastAPI(title="Masking Application", lifespan=lifespan)


@app.middleware("http")
async def only_portal_may_embed(request, call_next):
    """The main portal shows this app inside its Upload page; no other site may."""
    resp = await call_next(request)
    main = urlsplit(get_settings().MAIN_APP_URL)
    resp.headers["Content-Security-Policy"] = f"frame-ancestors 'self' {main.scheme}://{main.netloc}"
    return resp


@app.get("/launch")
async def launch(ticket: str = ""):
    """Entry point from the main app's Upload button (single login)."""
    s = get_settings()
    if s.TEST_MODE:
        return RedirectResponse("/", status_code=303)
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(_main("/masking/redeem"), json={"ticket": ticket}, headers=_headers())
    except httpx.HTTPError:
        return _error_page("The main portal could not be reached. Please try again.", "portal-unreachable")
    if r.status_code != 200:
        return _error_page(_detail(r), "signed-out" if r.status_code in (401, 403) else "portal-unreachable")
    body = r.json()
    sid = store.create_session(body["token"], body["user"], body.get("pii_labels") or {})
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(COOKIE, sid, httponly=True, samesite="lax", secure=s.COOKIE_SECURE,
                    max_age=12 * 3600)
    return resp


@app.get("/logout")
async def logout(mg_session: str | None = Cookie(default=None)):
    if get_settings().TEST_MODE:
        return RedirectResponse("/", status_code=303)
    if mg_session:
        store.delete_session(mg_session)
    resp = RedirectResponse(get_settings().MAIN_APP_URL, status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


def _error_page(message: str, status: str) -> HTMLResponse:
    """`status` tells the main portal what went wrong when this app is shown inside
    its Upload page (same messages as frontend/src/embed.js)."""
    from html import escape
    main = escape(get_settings().MAIN_APP_URL)
    return HTMLResponse(status_code=401, content=f"""<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>MedMax · Masking Application</title>
<body style="font-family:'DM Sans',-apple-system,'Segoe UI',Roboto,sans-serif;background:#f8f7f5;color:#1a1a1a;margin:0">
<div style="max-width:440px;margin:12vh auto;background:#fff;border:1px solid rgba(0,0,0,.08);border-radius:12px;padding:28px;text-align:center">
<div style="font-size:17px;font-weight:600;letter-spacing:-.3px;margin-bottom:14px">Med<span style="color:#2563eb">Max</span></div>
<h2 style="margin:0 0 10px;font-size:16px;font-weight:600">Couldn't open the Masking Application</h2>
<p style="color:#6b6b6b;font-size:13px">{escape(message)}</p>
<a href="{main}" target="_top" style="display:inline-block;margin-top:10px;padding:7px 16px;background:#2563eb;color:#fff;border-radius:8px;text-decoration:none;font-size:13px;font-weight:500">Back to main portal</a>
</div>
<script>if (window.parent !== window) window.parent.postMessage({{source: "medmax-masking", type: "{status}"}}, "*")</script>
</body>""")


@app.get("/api/config")
async def config():
    """Public: where to send someone who isn't signed in."""
    s = get_settings()
    return {"main_app_url": s.MAIN_APP_URL, "test_mode": s.TEST_MODE}


@app.get("/api/me")
async def me(sess: dict = Depends(current)):
    s = get_settings()
    return {
        "user": sess["user"],
        "main_app_url": s.MAIN_APP_URL,
        "retention_days": s.RETENTION_DAYS,
        "test_mode": s.TEST_MODE,
    }


@app.post("/api/uploads")
async def upload(files: list[UploadFile] = File(...), sess: dict = Depends(current)):
    s = get_settings()
    user = sess["user"]
    batch = os.urandom(8).hex()
    day_dir = s.data_path / "files" / time.strftime("%Y/%m/%d")
    day_dir.mkdir(parents=True, exist_ok=True)
    out = []
    for f in files:
        data = await f.read()
        name = os.path.basename(f.filename or "upload.pdf")
        if len(data) > s.MAX_UPLOAD_MB * 1024 * 1024:
            raise HTTPException(status_code=413, detail=f"{name} is larger than {s.MAX_UPLOAD_MB} MB")
        if not name.lower().endswith(".pdf") or data.lstrip()[:5] != b"%PDF-":
            raise HTTPException(status_code=400, detail=f"{name} is not a PDF")
        digest = hashlib.sha256(data).hexdigest()
        dup = store.find_by_hash(user["department"], digest)
        if dup and dup["status"] not in ("error", "sent", "removed"):
            # Same file is still being worked on — show that one, don't mask twice.
            out.append({**_public(dup, sess), "duplicate": True})
            continue
        note = None
        if dup and dup["status"] == "sent":
            # Already sent once. Allow it again (the main portal accepts it only
            # if that sheet was deleted there, otherwise it reports a duplicate).
            when = time.strftime("%d %b %Y %H:%M", time.localtime(dup["sent_at"] or dup["created_at"]))
            note = (f"This file was already sent to the main portal on {when}. Sending it "
                    "again only works if that sheet was deleted in the main portal.")
        row = store.add_upload(
            batch_id=batch, user_id=user["id"], user_name=user.get("full_name"),
            department=user["department"], file_name=name, source_hash=digest, note=note,
            pii_labels=sess["labels"],
        )
        path = day_dir / f"{row['id']}.pdf"
        path.write_bytes(data)
        row = store.update_upload(row["id"], original_path=str(path))
        _pool.submit(run_masking, row["id"])
        out.append(_public(row, sess))
    return out


@app.get("/api/uploads")
async def history(scope: str = "dept", sess: dict = Depends(current)):
    user = sess["user"]
    rows = store.list_uploads(user["department"], user["id"] if scope == "mine" else None)
    return [_public(u, sess) for u in rows if u["status"] != "removed"]


@app.get("/api/uploads/{upload_id}")
async def get_one(upload_id: str, sess: dict = Depends(current)):
    return _public(_own_dept(sess, upload_id), sess)


def _pdf(path: str | None, name: str) -> FileResponse:
    if not path or not os.path.exists(path):
        raise HTTPException(status_code=404, detail="File no longer available")
    return FileResponse(path, media_type="application/pdf", filename=name,
                        content_disposition_type="inline",
                        headers={"Cache-Control": "no-store"})


@app.get("/api/uploads/{upload_id}/masked.pdf")
async def masked_pdf(upload_id: str, sess: dict = Depends(current)):
    u = _own_dept(sess, upload_id)
    return _pdf(u["masked_path"], "masked-" + u["file_name"])


@app.get("/api/uploads/{upload_id}/original.pdf")
async def original_pdf(upload_id: str, sess: dict = Depends(current)):
    u = _own_dept(sess, upload_id)
    return _pdf(u["original_path"], u["file_name"])


class UploadPatch(BaseModel):
    mrn: str


@app.patch("/api/uploads/{upload_id}")
async def set_mrn(upload_id: str, body: UploadPatch, sess: dict = Depends(current)):
    u = _own_dept(sess, upload_id)
    if u["status"] in ("sent", "sending"):
        raise HTTPException(status_code=409, detail="Already sent")
    mrn = clean_mrn(body.mrn)
    if not mrn:
        raise HTTPException(status_code=400, detail="MRN must be 2–20 letters, digits or hyphens")
    return _public(store.update_upload(upload_id, mrn=mrn), sess)


class Box(BaseModel):
    page: int = Field(ge=0)
    x0: float = Field(ge=0, le=1)
    y0: float = Field(ge=0, le=1)
    x1: float = Field(ge=0, le=1)
    y1: float = Field(ge=0, le=1)


class BoxesBody(BaseModel):
    boxes: list[Box]


@app.post("/api/uploads/{upload_id}/boxes")
async def add_boxes(upload_id: str, body: BoxesBody, sess: dict = Depends(current)):
    """Black out extra areas by hand, then re-mask + re-check."""
    u = _own_dept(sess, upload_id)
    if u["status"] in ("sent", "sending", "masking"):
        raise HTTPException(status_code=409, detail=f"Can't change a document that is {u['status']}")
    boxes = (u["extra_boxes"] or []) + [
        {"page": b.page, "x0": min(b.x0, b.x1), "y0": min(b.y0, b.y1),
         "x1": max(b.x0, b.x1), "y1": max(b.y0, b.y1)}
        for b in body.boxes if abs(b.x1 - b.x0) > 0.002 and abs(b.y1 - b.y0) > 0.002
    ]
    # Re-mask with the newest label wordings from the main portal.
    row = store.update_upload(upload_id, extra_boxes=boxes, pii_labels=sess["labels"],
                              status="masking", message="")
    _pool.submit(run_masking, upload_id)
    return _public(row, sess)


@app.post("/api/uploads/{upload_id}/send")
async def send(upload_id: str, sess: dict = Depends(current)):
    """Send ONLY the masked PDF + MRN to the main app."""
    if get_settings().TEST_MODE:
        raise HTTPException(status_code=409, detail="Test mode — documents are never sent. "
                                                    "Download the masked PDF to review it.")
    u = _own_dept(sess, upload_id)
    if u["status"] == "blocked":
        raise HTTPException(status_code=409, detail="Patient details are still readable — black them out first")
    if u["status"] not in ("ready", "send_failed", "duplicate"):
        raise HTTPException(status_code=409, detail=f"This document is {u['status']}")
    mrn = clean_mrn(u["mrn"])
    if not mrn:
        raise HTTPException(status_code=400, detail="Enter the patient's MRN before sending")
    if not u["masked_path"] or not os.path.exists(u["masked_path"]):
        raise HTTPException(status_code=409, detail="Masked file is missing — re-upload the document")
    if not store.claim_for_send(upload_id):
        raise HTTPException(status_code=409, detail="Already being sent")
    try:
        async with httpx.AsyncClient(timeout=120) as c:
            with open(u["masked_path"], "rb") as fh:
                r = await c.post(
                    _main("/masking/upload"),
                    headers=_headers(sess["token"]),
                    files={"file": (u["file_name"], fh, "application/pdf")},
                    data={"mrn": mrn, "source_file_hash": u["source_hash"], "file_name": u["file_name"]},
                )
    except httpx.HTTPError:
        # No reply: the main portal may or may not have created the sheet.
        store.update_upload(upload_id, status="send_failed", send_unknown=1,
                            message="The main portal could not be reached. Try sending again.")
        raise HTTPException(status_code=503, detail="The main portal could not be reached")
    if r.status_code == 201:
        row = store.update_upload(upload_id, status="sent", sheet_id=r.json()["id"],
                                  sent_at=time.time(), send_unknown=0, message="")
        logger.info("send: %s → sheet %s", upload_id, row["sheet_id"])
        return _public(row, sess)
    if r.status_code == 409:
        return _duplicate(upload_id, u, r, sess)
    msg = _detail(r)
    store.update_upload(upload_id, status="send_failed", message=msg)
    raise HTTPException(status_code=401 if r.status_code == 401 else 400, detail=msg)


def _duplicate(upload_id: str, u: dict, r: httpx.Response, sess: dict) -> dict:
    """The main portal already holds this file (409).

    - Our own earlier send of THIS upload got no reply (send_unknown) → that send
      arrived; record it as sent.
    - Otherwise it's a real duplicate: tell staff to delete the sheet in the main
      portal and send again, or upload a different document. Sending again is
      allowed (it succeeds once that sheet is deleted).
    """
    try:
        detail = r.json().get("detail") or {}
    except Exception:  # noqa: BLE001
        detail = {}
    existing = detail.get("duplicate_of") if isinstance(detail, dict) else None
    if u.get("send_unknown"):
        row = store.update_upload(upload_id, status="sent", sheet_id=existing,
                                  sent_at=time.time(), send_unknown=0, message="")
        logger.info("send: %s — earlier send had arrived (sheet %s)", upload_id, existing)
        return _public(row, sess)

    first = store.sent_with_sheet(existing) if existing else None
    when = (" on " + time.strftime("%d %b %Y %H:%M", time.localtime(first["sent_at"]))
            if first else "")
    message = (f"Duplicate — this document is already in the main portal (sent{when}). "
               "Either delete that sheet in the main portal and send again, "
               "or upload a different document.")
    row = store.update_upload(upload_id, status="duplicate", sheet_id=existing, message=message)
    logger.info("send: %s is a duplicate of sheet %s", upload_id, existing)
    return _public(row, sess)


@app.delete("/api/uploads/{upload_id}", status_code=204)
async def remove(upload_id: str, sess: dict = Depends(current)):
    u = _own_dept(sess, upload_id)
    if u["status"] in ("sent", "sending"):
        raise HTTPException(status_code=409, detail="Sent documents stay in the history")
    if u["status"] == "masking":
        raise HTTPException(status_code=409, detail="Wait until masking finishes")
    for p in (u["original_path"], u["masked_path"], u["original_path"] and work_path(u)):
        if p and os.path.exists(p):
            os.unlink(p)
    store.update_upload(upload_id, status="removed", purged_at=time.time())
    return Response(status_code=204)


# ── Built frontend (production) ──────────────────────────────────────────────

_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if _DIST.exists():
    app.mount("/assets", StaticFiles(directory=_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        f = (_DIST / path).resolve()
        if path and f.is_file() and f.is_relative_to(_DIST):
            return FileResponse(f)
        return FileResponse(_DIST / "index.html")
