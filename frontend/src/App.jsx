import { useCallback, useEffect, useRef, useState } from "react";
import {
  addBoxes, getConfig, getMe, getUpload, listUploads, maskedUrl, originalUrl,
  removeUpload, sendUpload, setMrn, uploadFiles,
} from "./api";
import { buildPdfFromImages } from "./buildPdf";
import PdfView from "./PdfView";

const BATCH_KEY = "mg_batch_v1";
const LIVE = new Set(["masking", "sending"]);
const MRN_RE = /^[A-Za-z0-9-]{2,20}$/;

const STATUS = {
  masking: { label: "Masking…", cls: "st-busy" },
  ready: { label: "Ready to check", cls: "st-ready" },
  blocked: { label: "Needs black-out", cls: "st-bad" },
  error: { label: "Masking failed", cls: "st-bad" },
  sending: { label: "Sending…", cls: "st-busy" },
  sent: { label: "Sent ✓", cls: "st-done" },
  send_failed: { label: "Send failed", cls: "st-bad" },
  duplicate: { label: "Duplicate", cls: "st-ready" },
};

function loadBatch() {
  try {
    return JSON.parse(sessionStorage.getItem(BATCH_KEY)) || [];
  } catch {
    return [];
  }
}

export default function App() {
  const [me, setMe] = useState(null);
  const [authError, setAuthError] = useState("");
  const [mainUrl, setMainUrl] = useState("");
  const [tab, setTab] = useState("upload");

  useEffect(() => {
    getConfig().then((c) => setMainUrl(c.main_app_url)).catch(() => {});
    getMe()
      .then((m) => {
        setMe(m);
        setMainUrl(m.main_app_url);
      })
      .catch((e) => setAuthError(e.message));
  }, []);

  if (authError) {
    return (
      <div className="center-card">
        <h2>Please open Upload from the main portal</h2>
        <p>
          The Masking Application uses your main portal login. Log in there and
          click <b>Upload</b> — you'll be brought here automatically.
        </p>
        <p className="muted">{authError}</p>
        {mainUrl && (
          <a className="btn primary" href={mainUrl}>
            Go to main portal
          </a>
        )}
      </div>
    );
  }
  if (!me) return <div className="center-card">Loading…</div>;

  return (
    <div className="shell">
      <header className="topbar">
        <div className="brand">
          <span className="wordmark">Med<span>Max</span></span>
          <span className="divider" aria-hidden="true" />
          <span>🛡️ Masking</span>
          <span className="muted">patient details stay on this server</span>
        </div>
        <nav className="tabs">
          <button className={tab === "upload" ? "on" : ""} onClick={() => setTab("upload")}>Upload</button>
          <button className={tab === "history" ? "on" : ""} onClick={() => setTab("history")}>My uploads</button>
        </nav>
        <div className="who">
          <span className="dept"><span aria-hidden="true">🏥</span>{me.user.department_label}</span>
          <b>{me.user.full_name}</b>
          {!me.test_mode && (
            <>
              <a className="btn" href={`${me.main_app_url}/sheets`}>Back to main portal</a>
              <a className="btn ghost" href="/logout">Sign out</a>
            </>
          )}
        </div>
      </header>
      {me.test_mode && (
        <div className="test-banner">
          <b>TEST MODE</b> — try the masking on your own PDFs. Not connected to any portal;
          nothing is sent anywhere. Download the masked PDF to review the result.
        </div>
      )}
      {tab === "upload" ? <UploadTab me={me} /> : <HistoryTab me={me} onOpen={() => setTab("upload")} />}
    </div>
  );
}

// ── Upload + check + send ────────────────────────────────────────────────────

function UploadTab({ me }) {
  const [rows, setRows] = useState(loadBatch);
  const [selected, setSelected] = useState(() => loadBatch()[0]?.id || null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");
  const pdfInput = useRef(null);
  const photoInput = useRef(null);

  useEffect(() => {
    try {
      sessionStorage.setItem(BATCH_KEY, JSON.stringify(rows));
    } catch {
      /* storage unavailable — batch just isn't restored on reload */
    }
  }, [rows]);

  // Keep client-side flags across server refreshes: `justSent` = sent during
  // this visit (only that triggers the automatic return to the main portal).
  const merge = useCallback(
    (u) =>
      setRows((rs) =>
        rs.map((r) =>
          r.id === u.id
            ? { ...u, justSent: r.justSent || (r.status !== "sent" && u.status === "sent") }
            : r,
        ),
      ),
    [],
  );

  // Poll documents that are still masking / sending.
  const rowsRef = useRef(rows);
  rowsRef.current = rows;
  useEffect(() => {
    const t = setInterval(async () => {
      for (const r of rowsRef.current.filter((x) => LIVE.has(x.status))) {
        try {
          merge(await getUpload(r.id));
        } catch {
          /* transient — next tick */
        }
      }
    }, 1500);
    return () => clearInterval(t);
  }, [merge]);

  // Everything in this batch sent → back to the main portal's sheet list.
  const done =
    rows.length > 0 && rows.every((r) => r.status === "sent") && rows.some((r) => r.justSent);
  useEffect(() => {
    if (!done) return;
    const t = setTimeout(() => {
      sessionStorage.removeItem(BATCH_KEY);
      window.location.assign(`${me.main_app_url}/sheets`);
    }, 2500);
    return () => clearTimeout(t);
  }, [done, me.main_app_url]);

  async function add(files) {
    if (!files.length) return;
    setError("");
    setInfo("");
    setBusy("Uploading…");
    try {
      const created = await uploadFiles(files);
      setRows((rs) => {
        const ids = new Set(rs.map((r) => r.id));
        return [...rs, ...created.filter((c) => !ids.has(c.id))];
      });
      if (created.some((c) => c.duplicate)) {
        setInfo("That file is already in your list (still being checked) — it was not uploaded twice.");
      }
      if (!selected && created[0]) setSelected(created[0].id);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy("");
    }
  }

  async function onPdfs(e) {
    const files = [...e.target.files];
    e.target.value = "";
    await add(files);
  }

  async function onPhotos(e) {
    const images = [...e.target.files];
    e.target.value = "";
    if (!images.length) return;
    setBusy("Preparing photos…");
    try {
      const stamp = new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-");
      const pdf = await buildPdfFromImages(images, {
        fileName: `phone-scan-${stamp}.pdf`,
        onProgress: (d, t) => setBusy(`Preparing page ${d}/${t}…`),
      });
      await add([pdf]);
    } catch (err) {
      setError(err.message);
      setBusy("");
    }
  }

  const current = rows.find((r) => r.id === selected) || null;

  return (
    <main className="workspace">
      <aside className="files">
        <div
          className="drop"
          onDragOver={(e) => e.preventDefault()}
          onDrop={(e) => {
            e.preventDefault();
            add([...e.dataTransfer.files].filter((f) => f.name.toLowerCase().endsWith(".pdf")));
          }}
        >
          <p>Drop PDF files here</p>
          <button className="btn primary" onClick={() => pdfInput.current.click()}>Choose PDFs</button>
          <button className="btn" onClick={() => photoInput.current.click()}>📷 Take photos</button>
          <p className="muted small">One patient per document. Photos taken together become one document.</p>
          <input ref={pdfInput} type="file" accept="application/pdf,.pdf" multiple hidden onChange={onPdfs} />
          <input ref={photoInput} type="file" accept="image/*" capture="environment" multiple hidden onChange={onPhotos} />
        </div>
        {busy && <div className="note busy">{busy}</div>}
        {error && <div className="note bad">{error}</div>}
        {info && <div className="note warn">{info}</div>}
        {done && <div className="note good">All documents sent — returning to the main portal…</div>}
        <ul className="file-list">
          {rows.map((r) => (
            <li key={r.id} className={r.id === selected ? "sel" : ""} onClick={() => setSelected(r.id)}>
              <span className="fname">{r.file_name}</span>
              <span className={`status ${STATUS[r.status]?.cls || ""}`}>{STATUS[r.status]?.label || r.status}</span>
            </li>
          ))}
        </ul>
      </aside>
      {current ? (
        <Checker key={current.id} upload={current} testMode={me.test_mode} mainUrl={me.main_app_url} onChange={merge} onRemoved={(id) => {
          setRows((rs) => rs.filter((r) => r.id !== id));
          setSelected((s) => (s === id ? rows.find((r) => r.id !== id)?.id || null : s));
        }} />
      ) : (
        <section className="empty">
          <h2>Upload charge sheets to begin</h2>
          <p>
            Each document is masked on this server. You'll see the masked version and
            the MRN before anything is sent to the main portal.
          </p>
        </section>
      )}
    </main>
  );
}

function Checker({ upload, testMode, mainUrl, onChange, onRemoved }) {
  const [mrn, setMrnText] = useState(upload.mrn || "");
  const [drawing, setDrawing] = useState(false);
  const [pending, setPending] = useState([]);
  const [msg, setMsg] = useState("");
  const [working, setWorking] = useState(false);

  // Pick up the detected MRN once masking finishes (unless staff typed one).
  const prevStatus = useRef(upload.status);
  useEffect(() => {
    if (prevStatus.current === "masking" && upload.status !== "masking" && !mrn) {
      setMrnText(upload.mrn || "");
    }
    prevStatus.current = upload.status;
  }, [upload.status, upload.mrn, mrn]);

  const st = STATUS[upload.status] || { label: upload.status, cls: "" };
  const locked = ["sent", "sending", "masking"].includes(upload.status);
  const mrnOk = MRN_RE.test(mrn.trim());
  const canSend = ["ready", "send_failed", "duplicate"].includes(upload.status) && mrnOk && !pending.length && !drawing;
  const isDuplicate = upload.status === "duplicate";

  async function act(fn) {
    setWorking(true);
    setMsg("");
    try {
      await fn();
    } catch (e) {
      setMsg(e.message);
    } finally {
      setWorking(false);
    }
  }

  const applyBoxes = () =>
    act(async () => {
      onChange(await addBoxes(upload.id, pending));
      setPending([]);
      setDrawing(false);
    });

  const send = () =>
    act(async () => {
      if (mrn.trim().toUpperCase() !== (upload.mrn || "")) {
        onChange(await setMrn(upload.id, mrn.trim()));
      }
      onChange(await sendUpload(upload.id));
    }).catch(() => {});

  return (
    <section className="checker">
      <div className="preview">
        {upload.status === "masking" ? (
          <div className="pdf-loading">Blacking out patient details and double-checking…</div>
        ) : upload.page_count ? (
          <PdfView
            url={maskedUrl(upload)}
            drawing={drawing}
            boxes={pending}
            onAddBox={(b) => setPending((p) => [...p, b])}
          />
        ) : (
          <div className="pdf-error">{upload.message || "No preview available"}</div>
        )}
      </div>
      <div className="panel">
        <div className={`status big ${st.cls}`}>{st.label}</div>
        <h3 className="fname-big">{upload.file_name}</h3>

        {upload.note && upload.status !== "sent" && <div className="note warn">{upload.note}</div>}
        {upload.status === "ready" && !upload.message && (
          <div className="note good">✔ Patient details blacked out and double-checked</div>
        )}
        {isDuplicate ? (
          <div className="dup-box">
            <div className="dup-title">⚠ Duplicate record — not sent</div>
            <p>{upload.message}</p>
            <ol>
              <li>Delete that sheet in the main portal, then click <b>Send again</b>, or</li>
              <li><b>Remove</b> this one and upload a different document.</li>
            </ol>
            {upload.sheet_id && (
              <a className="btn small" href={`${mainUrl}/sheets/${upload.sheet_id}`} target="_blank" rel="noreferrer">
                Open existing sheet in main portal ↗
              </a>
            )}
          </div>
        ) : upload.message && (
          <div className={`note ${upload.status === "sent" ? "good" : upload.status === "ready" ? "warn" : "bad"}`}>{upload.message}</div>
        )}
        {upload.fields_found?.length > 0 && (
          <p className="muted small">Masked: {upload.fields_found.map((f) => f.replace("_", " ")).join(", ")}</p>
        )}

        <label className="lbl">MRN (read from the patient label)</label>
        <input
          className={`mrn ${mrn && !mrnOk ? "invalid" : ""}`}
          value={mrn}
          disabled={locked}
          onChange={(e) => setMrnText(e.target.value.toUpperCase())}
          placeholder="Type the MRN"
        />
        <p className="muted small">
          {upload.mrn_detected
            ? "Compare with the original. Correct it here if it is wrong."
            : "The MRN could not be read — check the original and type it in."}
        </p>

        <div className="actions">
          <a className="btn" href={originalUrl(upload)} target="_blank" rel="noreferrer">View original</a>
          {!locked && !drawing && (
            <button className="btn" onClick={() => setDrawing(true)} disabled={!upload.page_count}>
              ⬛ Black out another area
            </button>
          )}
        </div>

        {drawing && (
          <div className="note warn">
            Drag over the page to mark areas to black out ({pending.length} marked).
            <div className="actions">
              <button className="btn primary" disabled={!pending.length || working} onClick={applyBoxes}>
                Apply black-out
              </button>
              <button className="btn ghost" onClick={() => { setDrawing(false); setPending([]); }}>Cancel</button>
            </div>
          </div>
        )}

        {upload.status === "sent" ? (
          <div className="note good">Sent to the main portal. It will appear in the sheet list as Processing.</div>
        ) : (
          <div className="actions send">
            {testMode ? (
              upload.page_count > 0 && upload.status !== "masking" && (
                <a className="btn primary big" href={maskedUrl(upload)} download={`masked-${upload.file_name}`}>
                  Download masked PDF
                </a>
              )
            ) : (
              <button className="btn primary big" disabled={!canSend || working} onClick={send}>
                {upload.status === "sending" || working ? "Sending…" : isDuplicate ? "Send again" : "Send to main portal"}
              </button>
            )}
            {!locked && (
              <button className="btn ghost" disabled={working} onClick={() => act(async () => {
                await removeUpload(upload.id);
                onRemoved(upload.id);
              })}>
                Remove
              </button>
            )}
          </div>
        )}
        {msg && <div className="note bad">{msg}</div>}
      </div>
    </section>
  );
}

// ── History ──────────────────────────────────────────────────────────────────

function HistoryTab({ me }) {
  const [scope, setScope] = useState("mine");
  const [rows, setRows] = useState(null);
  const [error, setError] = useState("");

  const load = useCallback(() => {
    listUploads(scope).then(setRows).catch((e) => setError(e.message));
  }, [scope]);
  useEffect(() => {
    load();
  }, [load]);

  async function retry(id) {
    try {
      await sendUpload(id);
    } catch (e) {
      setError(e.message);
    }
    load();
  }

  return (
    <main className="history">
      <div className="history-head">
        <h2>Uploads</h2>
        <select value={scope} onChange={(e) => setScope(e.target.value)}>
          <option value="mine">Mine</option>
          <option value="dept">All of {me.user.department_label}</option>
        </select>
        <span className="muted small">Originals are deleted automatically after {me.retention_days} days.</span>
      </div>
      {error && <div className="note bad">{error}</div>}
      {!rows ? (
        <p>Loading…</p>
      ) : !rows.length ? (
        <p className="muted">Nothing uploaded yet.</p>
      ) : (
        <div className="table-wrap">
        <table>
          <thead>
            <tr><th>Uploaded</th><th>File</th><th>MRN</th><th>By</th><th>Status</th><th /></tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td>{new Date(r.created_at * 1000).toLocaleString()}</td>
                <td>{r.file_name}</td>
                <td className="mono">{r.mrn || "—"}</td>
                <td>{r.user_name}</td>
                <td><span className={`status ${STATUS[r.status]?.cls || ""}`}>{STATUS[r.status]?.label || r.status}</span>{r.message && <div className="muted small">{r.message}</div>}</td>
                <td className="row-actions">
                  {!r.purged && <a href={originalUrl(r)} target="_blank" rel="noreferrer">Original</a>}
                  {r.status === "send_failed" && r.mine && <button className="btn small" onClick={() => retry(r.id)}>Retry send</button>}
                  {r.status === "duplicate" && r.mine && !r.purged && <button className="btn small" onClick={() => retry(r.id)}>Send again</button>}
                  {r.status === "duplicate" && r.sheet_id && (
                    <a href={`${me.main_app_url}/sheets/${r.sheet_id}`} target="_blank" rel="noreferrer">Existing sheet ↗</a>
                  )}
                  {r.purged && <span className="muted small">files deleted</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
      )}
    </main>
  );
}
