"""SQLite storage for the Masking Application (sessions + uploads).

Small and local on purpose: this runs on the hospital's server, holds no users
of its own (identity comes from the main app's one-time ticket) and keeps
uploads only for the retention period.
"""

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager

from backend.config import get_settings

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id           TEXT PRIMARY KEY,
    token        TEXT NOT NULL,
    user_json    TEXT NOT NULL,
    labels_json  TEXT NOT NULL DEFAULT '{}',
    checked_at   REAL NOT NULL,
    created_at   REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS uploads (
    id            TEXT PRIMARY KEY,
    batch_id      TEXT,
    user_id       TEXT NOT NULL,
    user_name     TEXT,
    department    TEXT NOT NULL,
    file_name     TEXT NOT NULL,
    source_hash   TEXT NOT NULL,
    original_path TEXT,
    masked_path   TEXT,
    page_count    INTEGER,
    status        TEXT NOT NULL,          -- masking | ready | blocked | error | sending | sent | send_failed | duplicate
    message       TEXT,
    note          TEXT,                   -- e.g. "already sent on …" (kept across re-masking)
    fields_found  TEXT NOT NULL DEFAULT '[]',
    mrn_detected  TEXT,
    mrn           TEXT,
    extra_boxes   TEXT NOT NULL DEFAULT '[]',
    pii_labels    TEXT NOT NULL DEFAULT '{}', -- extra label wordings this upload is masked with
    sheet_id      TEXT,                   -- sent: our sheet; duplicate: the sheet already there
    send_unknown  INTEGER NOT NULL DEFAULT 0, -- 1 = last send's outcome unknown (no reply)
    created_at    REAL NOT NULL,
    sent_at       REAL,
    purged_at     REAL
);
CREATE INDEX IF NOT EXISTS ix_uploads_dept ON uploads(department, created_at);
"""

_JSON_COLS = ("fields_found", "extra_boxes", "pii_labels")


def _db() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        path = get_settings().data_path / "masking.sqlite3"
        _conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.executescript(_SCHEMA)
        # Columns added after a hospital's DB was created (CREATE IF NOT EXISTS
        # never alters an existing table).
        for col, decl in (("note", "TEXT"), ("pii_labels", "TEXT NOT NULL DEFAULT '{}'"),
                          ("send_unknown", "INTEGER NOT NULL DEFAULT 0")):
            try:
                _conn.execute(f"ALTER TABLE uploads ADD COLUMN {col} {decl}")
            except sqlite3.OperationalError:
                pass  # already there
    return _conn


@contextmanager
def _cursor():
    with _lock:
        yield _db()


def _row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for c in _JSON_COLS:
        if c in d and d[c] is not None:
            d[c] = json.loads(d[c])
    return d


# ── Sessions ─────────────────────────────────────────────────────────────────

def create_session(token: str, user: dict, labels: dict) -> str:
    sid = uuid.uuid4().hex + uuid.uuid4().hex
    now = time.time()
    with _cursor() as db:
        db.execute(
            "INSERT INTO sessions VALUES (?,?,?,?,?,?)",
            (sid, token, json.dumps(user), json.dumps(labels), now, now),
        )
    return sid


def get_session(sid: str) -> dict | None:
    with _cursor() as db:
        r = db.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["user"] = json.loads(d.pop("user_json"))
    d["labels"] = json.loads(d.pop("labels_json"))
    return d


def refresh_session(sid: str, token: str, user: dict, labels: dict) -> None:
    with _cursor() as db:
        db.execute(
            "UPDATE sessions SET token=?, user_json=?, labels_json=?, checked_at=? WHERE id=?",
            (token, json.dumps(user), json.dumps(labels), time.time(), sid),
        )


def delete_session(sid: str) -> None:
    with _cursor() as db:
        db.execute("DELETE FROM sessions WHERE id=?", (sid,))


# ── Uploads ──────────────────────────────────────────────────────────────────

def add_upload(**fields) -> dict:
    fields.setdefault("id", uuid.uuid4().hex)
    fields.setdefault("created_at", time.time())
    fields.setdefault("status", "masking")
    for c in _JSON_COLS:
        if c in fields:
            fields[c] = json.dumps(fields[c])
    cols = ",".join(fields)
    with _cursor() as db:
        db.execute(f"INSERT INTO uploads ({cols}) VALUES ({','.join('?' * len(fields))})",
                   tuple(fields.values()))
    return get_upload(fields["id"])


def get_upload(upload_id: str) -> dict | None:
    with _cursor() as db:
        return _row(db.execute("SELECT * FROM uploads WHERE id=?", (upload_id,)).fetchone())


def update_upload(upload_id: str, **fields) -> dict | None:
    for c in _JSON_COLS:
        if c in fields:
            fields[c] = json.dumps(fields[c])
    sets = ",".join(f"{k}=?" for k in fields)
    with _cursor() as db:
        db.execute(f"UPDATE uploads SET {sets} WHERE id=?", (*fields.values(), upload_id))
    return get_upload(upload_id)


def claim_for_send(upload_id: str) -> bool:
    """Atomically move ready/send_failed/duplicate → sending, so a double click
    can't send twice."""
    with _cursor() as db:
        cur = db.execute(
            "UPDATE uploads SET status='sending' WHERE id=? "
            "AND status IN ('ready','send_failed','duplicate')",
            (upload_id,),
        )
        return cur.rowcount == 1


def sent_with_sheet(sheet_id: str) -> dict | None:
    """The upload that created main-portal sheet `sheet_id`, if it was sent from here."""
    with _cursor() as db:
        return _row(db.execute(
            "SELECT * FROM uploads WHERE sheet_id=? AND status='sent' AND sent_at IS NOT NULL "
            "ORDER BY sent_at LIMIT 1",
            (sheet_id,),
        ).fetchone())


def list_uploads(department: str, user_id: str | None = None, limit: int = 200) -> list[dict]:
    q = "SELECT * FROM uploads WHERE department=?"
    args: list = [department]
    if user_id:
        q += " AND user_id=?"
        args.append(user_id)
    q += " ORDER BY created_at DESC LIMIT ?"
    args.append(limit)
    with _cursor() as db:
        return [_row(r) for r in db.execute(q, args).fetchall()]


def find_by_hash(department: str, source_hash: str) -> dict | None:
    with _cursor() as db:
        return _row(db.execute(
            "SELECT * FROM uploads WHERE department=? AND source_hash=? AND purged_at IS NULL "
            "ORDER BY created_at DESC LIMIT 1",
            (department, source_hash),
        ).fetchone())


def expired_uploads(cutoff: float) -> list[dict]:
    with _cursor() as db:
        return [_row(r) for r in db.execute(
            "SELECT * FROM uploads WHERE created_at < ? AND purged_at IS NULL", (cutoff,)
        ).fetchall()]


def stuck_masking() -> list[dict]:
    """Rows left in 'masking'/'sending' by a restart."""
    with _cursor() as db:
        return [_row(r) for r in db.execute(
            "SELECT * FROM uploads WHERE status IN ('masking','sending')"
        ).fetchall()]
