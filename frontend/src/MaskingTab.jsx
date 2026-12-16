import { useCallback, useEffect, useRef, useState } from "react";
import {
  addBoxes, getUpload, maskedUrl, originalUrl, removeUpload, sendUpload, setMrn, uploadFiles,
} from "./api";
import { buildPdfFromImages } from "./buildPdf";
import { embedded, tellPortal } from "./embed";
import { Icon } from "./icons";
import PdfView from "./PdfView";
import { LIVE, MAX_BATCH, MRN_RE, SENDABLE, mrnOf, statusOf } from "./shared";

const BATCH_KEY = "mg_batch_v1";
const ZOOMS = [0.5, 0.75, 1, 1.25, 1.5, 2];

function loadBatch() {
  try {
    return JSON.parse(sessionStorage.getItem(BATCH_KEY)) || [];
  } catch {
    return [];
  }
}

// ── Masking screen: recent files │ viewer │ details + actions ────────────────

export default function MaskingTab({ me, active }) {
  const [rows, setRows] = useState(loadBatch);
  const [selected, setSelected] = useState(() => loadBatch()[0]?.id || null);
  const [checked, setChecked] = useState(() => new Set()); // ticked for "Submit selected"
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");
  const [bulk, setBulk] = useState(null); // { running, currentId, done, total, sent, report }
  const [editing, setEditing] = useState(false); // staff is mid black-out on the open document
  const [dragOver, setDragOver] = useState(false);
  const leftRef = useRef(null);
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
  // this visit (only that triggers the automatic return to the main portal);
  // `mrnEdit` = the MRN staff typed, not yet saved on the server.
  const merge = useCallback(
    (u) =>
      setRows((rs) =>
        rs.map((r) =>
          r.id === u.id
            ? {
                ...u,
                mrnEdit: r.mrnEdit,
                justSent: r.justSent || (r.status !== "sent" && u.status === "sent"),
              }
            : r,
        ),
      ),
    [],
  );
  const setDraft = useCallback(
    (id, mrnEdit) => setRows((rs) => rs.map((r) => (r.id === id ? { ...r, mrnEdit } : r))),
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
      // Embedded: the portal changes page itself (else it would load inside its own frame).
      if (embedded) tellPortal("done");
      else window.location.assign(`${me.main_app_url}/sheets`);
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

  // ── Selecting several documents to submit together ──
  const tickable = rows.filter((r) => SENDABLE.has(r.status));
  const chosen = rows.filter((r) => checked.has(r.id) && SENDABLE.has(r.status));
  const needMrn = chosen.filter((r) => !MRN_RE.test(mrnOf(r)));
  const allTicked = tickable.length > 0 && tickable.every((r) => checked.has(r.id));
  const bulkRunning = !!bulk?.running;
  const atCap = chosen.length >= MAX_BATCH;
  const canBulk = chosen.length > 0 && !needMrn.length && !editing && !bulkRunning;

  const forgetReport = () => setBulk((b) => (b && !b.running ? null : b));
  const toggle = (id) => {
    forgetReport();
    setChecked((c) => {
      const n = new Set(c);
      if (!n.delete(id)) n.add(id);
      return n;
    });
  };
  const toggleAll = () => {
    forgetReport();
    // "Select all" never goes past the batch limit — it takes the first ones.
    setChecked(allTicked || atCap ? new Set() : new Set(tickable.slice(0, MAX_BATCH).map((r) => r.id)));
  };

  // Each selected document is sent on its own (its own masked PDF + MRN), one
  // after another. A 400 / 409 / "duplicate" on one never stops the others.
  // Two things DO stop the batch, because every remaining send would fail too:
  //   401 — the upload session / portal token has ended → ask staff to reopen Upload;
  //   503 — the main portal can't be reached.
  async function sendChosen() {
    const targets = chosen.slice(0, MAX_BATCH);
    const results = []; // one line per document tried: { id, name, ok, text }
    let halt = null; // "expired" | "unreachable"
    setBulk({ running: true, currentId: null, done: 0, total: targets.length, results: [], halt: null });
    for (const r of targets) {
      setBulk((b) => ({ ...b, currentId: r.id }));
      try {
        const mrn = mrnOf(r);
        if (mrn.toUpperCase() !== (r.mrn || "")) merge(await setMrn(r.id, mrn));
        const res = await sendUpload(r.id);
        merge(res);
        if (res.status === "sent") {
          results.push({ id: r.id, name: r.file_name, ok: true, text: "Submitted" });
          setChecked((c) => {
            const n = new Set(c);
            n.delete(r.id);
            return n;
          });
        } else {
          results.push({ id: r.id, name: r.file_name, ok: false, text: res.message || statusOf(res.status).label });
        }
      } catch (e) {
        results.push({ id: r.id, name: r.file_name, ok: false, text: e.message });
        if (e.status === 401 || e.status === 503) {
          halt = e.status === 401 ? "expired" : "unreachable";
          // The server may have recorded this document's failure — pick it up.
          getUpload(r.id).then(merge).catch(() => {});
          break;
        }
      }
      setBulk((b) => ({ ...b, done: b.done + 1 }));
    }
    setBulk({ running: false, currentId: null, done: results.length, total: targets.length, results, halt });
    leftRef.current?.scrollTo({ top: 0, behavior: "smooth" }); // the result summary sits at the top
  }

  const current = rows.find((r) => r.id === selected) || null;
  const testMode = me.test_mode;

  return (
    <main className="workspace" hidden={!active}>
      <aside className="left" ref={leftRef}>
        <div
          className={`card drop${dragOver ? " over" : ""}`}
          onDragOver={(e) => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragOver(false);
            add([...e.dataTransfer.files].filter((f) => f.name.toLowerCase().endsWith(".pdf")));
          }}
        >
          <Icon name="cloud-upload" size={46} className="drop-ico" />
          <p className="drop-title">Drop PDFs here</p>
          <p className="drop-or">or</p>
          <button className="btn primary glow" onClick={() => pdfInput.current.click()}>
            <Icon name="folder" size={18} /> Choose Files
          </button>
          <button className="btn link" onClick={() => photoInput.current.click()}>
            <Icon name="camera" size={16} /> Take photos
          </button>
          <p className="muted small">One patient per document. Photos taken together become one document.</p>
          <input ref={pdfInput} type="file" accept="application/pdf,.pdf" multiple hidden onChange={onPdfs} />
          <input ref={photoInput} type="file" accept="image/*" capture="environment" multiple hidden onChange={onPhotos} />
        </div>

        {busy && <div className="note busy">{busy}</div>}
        {error && <div className="note bad">{error}</div>}
        {info && <div className="note warn">{info}</div>}
        {done && <div className="note good">All documents sent — returning to the main portal…</div>}
        {!testMode && bulk && !bulkRunning && (
          <BulkReport
            bulk={bulk}
            mainUrl={me.main_app_url}
            onOpen={setSelected}
            onDismiss={() => setBulk(null)}
          />
        )}

        <div className="recent-head">
          <h3>Recent Files</h3>
          {!testMode && tickable.length > 0 && (
            <button className="link-btn" onClick={toggleAll}>
              {allTicked || atCap ? "Clear selection" : tickable.length > MAX_BATCH ? `Select first ${MAX_BATCH}` : "Select all"}
            </button>
          )}
        </div>
        <ul className="file-list">
          {rows.map((r) => {
            const st = statusOf(r.status);
            const isChosen = checked.has(r.id) && SENDABLE.has(r.status);
            const sendingNow = bulk?.running && bulk.currentId === r.id;
            const mrnMissing = isChosen && !MRN_RE.test(mrnOf(r));
            return (
              <li key={r.id} className={`${r.id === selected ? "sel" : ""}${isChosen ? " ticked" : ""}`}>
                {!testMode && (
                  <input
                    type="checkbox"
                    className="chk"
                    aria-label={`Select ${r.file_name} to submit`}
                    checked={isChosen}
                    disabled={!SENDABLE.has(r.status) || bulkRunning || (atCap && !isChosen)}
                    title={atCap && !isChosen ? `Up to ${MAX_BATCH} documents at a time` : undefined}
                    onChange={() => toggle(r.id)}
                  />
                )}
                <button className="file-main" onClick={() => setSelected(r.id)}>
                  <span className="pdf-ico" aria-hidden="true">PDF</span>
                  <span className="file-meta">
                    <span className="fname" title={r.file_name}>{r.file_name}</span>
                    <span className={`status tone-${sendingNow ? "busy" : mrnMissing ? "bad" : st.tone}`}>
                      <i className="dot" />
                      {sendingNow ? "Sending…" : mrnMissing ? "MRN needed" : st.label}
                    </span>
                  </span>
                  <Icon name="chevron-right" size={16} className="chev" />
                </button>
              </li>
            );
          })}
        </ul>
        {!rows.length && <p className="muted small list-empty">Files you upload appear here.</p>}

        {!testMode && (bulkRunning ? (
          <div className="sendbar" role="status">
            <div className="progress"><span style={{ width: `${(bulk.done / bulk.total) * 100}%` }} /></div>
            <p className="sendbar-line">Submitting {Math.min(bulk.done + 1, bulk.total)} of {bulk.total}…</p>
          </div>
        ) : chosen.length > 0 && (
          <div className="sendbar">
            {chosen.length > 0 && (
              <>
                <div className="sendbar-top">
                  <b>{chosen.length} selected</b>
                  <button className="link-btn" onClick={() => setChecked(new Set())}>Clear</button>
                </div>
                {atCap && (
                  <p className="sendbar-hint">
                    Up to {MAX_BATCH} documents at a time — submit these, then select the rest.
                  </p>
                )}
                {needMrn.length > 0 && (
                  <p className="sendbar-hint bad">
                    MRN needed for: {needMrn.map((r) => r.file_name).join(", ")}
                  </p>
                )}
                {!needMrn.length && editing && (
                  <p className="sendbar-hint">Apply or cancel the black-out first.</p>
                )}
                <button className="btn primary glow block" disabled={!canBulk} onClick={sendChosen}>
                  <Icon name="send" size={17} />
                  Submit {chosen.length} {chosen.length === 1 ? "document" : "documents"}
                </button>
              </>
            )}
          </div>
        ))}
      </aside>

      {current ? (
        <Checker
          key={current.id}
          upload={current}
          testMode={testMode}
          mainUrl={me.main_app_url}
          bulkRunning={bulkRunning}
          onChange={merge}
          onDraft={setDraft}
          onEditing={setEditing}
          onRemoved={(id) => {
            setRows((rs) => rs.filter((r) => r.id !== id));
            setChecked((c) => {
              const n = new Set(c);
              n.delete(id);
              return n;
            });
            setSelected((s) => (s === id ? rows.find((r) => r.id !== id)?.id || null : s));
          }}
        />
      ) : (
        <section className="card empty-card">
          <Icon name="shield" size={48} className="empty-ico" />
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

// What happened to each document in the last "Submit N documents".
function BulkReport({ bulk, mainUrl, onOpen, onDismiss }) {
  const ok = bulk.results.filter((r) => r.ok).length;
  const failed = bulk.results.length - ok;
  const notTried = bulk.total - bulk.results.length;
  const tone = bulk.halt ? "bad" : failed ? "warn" : "good";
  const title =
    failed || notTried
      ? `${ok} of ${bulk.total} submitted`
      : `✓ ${ok} ${ok === 1 ? "document" : "documents"} submitted`;
  return (
    <div className={`note bulk-report ${tone}`}>
      <div className="note-head">
        <b>{title}</b>
        <button className="link-btn" onClick={onDismiss}>Dismiss</button>
      </div>
      {bulk.halt === "expired" && (
        <>
          <p className="report-msg">
            Stopped — your upload session has ended. Open <b>Upload</b> from the main portal
            again, then submit the rest.
          </p>
          <a className="btn small report-link" href={`${mainUrl}/sheets`} target="_top">Go to main portal</a>
        </>
      )}
      {bulk.halt === "unreachable" && (
        <p className="report-msg">Stopped — the main portal could not be reached. Try again shortly.</p>
      )}
      {notTried > 0 && <p className="report-msg">{notTried} more {notTried === 1 ? "was" : "were"} not attempted.</p>}
      <div className="report-list">
        {bulk.results.map((f) =>
          f.ok ? (
            <div key={f.id} className="report-item ok">✓ <b>{f.name}</b></div>
          ) : (
            <button key={f.id} className="report-item" onClick={() => onOpen(f.id)}>
              ✗ <b>{f.name}</b> — {f.text}
            </button>
          ),
        )}
      </div>
    </div>
  );
}

// ── The open document: viewer + patient details + actions ────────────────────

function maskingCard(u) {
  switch (u.status) {
    case "masking":
      return { tone: "busy", title: "Masking…", sub: "Blacking out patient details and double-checking." };
    case "ready":
      // A message on a "ready" document means something may NOT be hidden —
      // never show the green "Completed" for that.
      return u.message
        ? { tone: "warn", title: "Please check", sub: u.message }
        : { tone: "good", title: "Completed", sub: "Patient details are hidden." };
    case "blocked":
      return { tone: "bad", title: "Needs black-out", sub: u.message || "Patient details are still readable." };
    case "error":
      return { tone: "bad", title: "Masking failed", sub: u.message || "Try again or re-upload." };
    case "sending":
      return { tone: "busy", title: "Sending…", sub: "Sending to the main portal." };
    case "sent":
      return { tone: "good", title: "Sent", sub: "Sent to the main portal. It will appear in the sheet list as Processing." };
    case "send_failed":
      return { tone: "bad", title: "Send failed", sub: u.message || "Try again." };
    case "duplicate":
      return { tone: "warn", title: "Duplicate", sub: "Already in the main portal — not sent." };
    default:
      return { tone: "", title: u.status, sub: u.message || "" };
  }
}

function Checker({ upload, testMode, mainUrl, bulkRunning, onChange, onDraft, onEditing, onRemoved }) {
  const [drawing, setDrawing] = useState(false);
  const [pending, setPending] = useState([]);
  const [msg, setMsg] = useState("");
  const [working, setWorking] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [pageNo, setPageNo] = useState(1);
  const [total, setTotal] = useState(upload.page_count || 1);
  const [isFull, setIsFull] = useState(false);
  const viewerRef = useRef(null);

  const mrn = upload.mrnEdit ?? upload.mrn ?? "";
  const locked = ["sent", "sending", "masking"].includes(upload.status);
  const mrnOk = MRN_RE.test(mrn.trim());
  const isDuplicate = upload.status === "duplicate";
  const canSend =
    SENDABLE.has(upload.status) && mrnOk && !pending.length && !drawing && !bulkRunning;
  const card = maskingCard(upload);
  const hasPreview = upload.status !== "masking" && upload.page_count > 0;
  // A blocked document still has readable patient details — never offer it.
  const canDownload = hasPreview && (testMode || upload.status !== "blocked");

  // Tell the list whether the open document has unapplied black-out boxes.
  const isEditing = drawing || pending.length > 0;
  useEffect(() => {
    onEditing(isEditing);
    return () => onEditing(false);
  }, [isEditing, onEditing]);

  useEffect(() => {
    const onFs = () => setIsFull(document.fullscreenElement === viewerRef.current);
    document.addEventListener("fullscreenchange", onFs);
    return () => document.removeEventListener("fullscreenchange", onFs);
  }, []);

  const zoomStep = (dir) => {
    const i = ZOOMS.indexOf(zoom);
    setZoom(ZOOMS[Math.min(ZOOMS.length - 1, Math.max(0, i + dir))]);
  };
  const toggleFullscreen = () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else viewerRef.current?.requestFullscreen?.();
  };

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

  const remove = () => {
    if (!window.confirm(`Delete "${upload.file_name}"?\n\nIt will be removed from this list and from the server.`)) return;
    act(async () => {
      await removeUpload(upload.id);
      onRemoved(upload.id);
    });
  };

  const submitLabel =
    upload.status === "sent" ? "Submitted ✓"
    : upload.status === "sending" || working ? "Submitting…"
    : isDuplicate ? "Submit again"
    : "Submit";

  return (
    <>
      <section className="card viewer" ref={viewerRef}>
        <header className="viewer-head">
          <span className="doc-ico"><Icon name="file" size={20} /></span>
          <h2 className="viewer-title" title={upload.file_name}>{upload.file_name}</h2>
          {hasPreview && <span className="pill">{pageNo} / {total}</span>}
          <div className="zoom">
            <button className="icon-btn" onClick={() => zoomStep(-1)} disabled={zoom <= ZOOMS[0]} aria-label="Zoom out">
              <Icon name="minus" size={18} />
            </button>
            <label className="zoom-select">
              <select value={zoom} onChange={(e) => setZoom(Number(e.target.value))} aria-label="Zoom">
                {ZOOMS.map((z) => <option key={z} value={z}>{Math.round(z * 100)}%</option>)}
              </select>
              <Icon name="chevron-down" size={14} />
            </label>
            <button className="icon-btn" onClick={() => zoomStep(1)} disabled={zoom >= ZOOMS[ZOOMS.length - 1]} aria-label="Zoom in">
              <Icon name="plus" size={18} />
            </button>
            {document.fullscreenEnabled && (
              <button className="icon-btn" onClick={toggleFullscreen} aria-label={isFull ? "Exit full screen" : "Full screen"}>
                <Icon name={isFull ? "shrink" : "expand"} size={17} />
              </button>
            )}
          </div>
        </header>
        <div className="viewer-body">
          {upload.status === "masking" ? (
            <div className="pdf-loading"><span className="spinner" />Blacking out patient details and double-checking…</div>
          ) : upload.page_count ? (
            <PdfView
              url={maskedUrl(upload)}
              zoom={zoom}
              drawing={drawing}
              boxes={pending}
              onAddBox={(b) => setPending((p) => [...p, b])}
              onInfo={({ total: t }) => setTotal(t)}
              onPage={setPageNo}
            />
          ) : (
            <div className="pdf-error">{upload.message || "No preview available"}</div>
          )}
        </div>
      </section>

      <aside className="right">
        <section className="card details">
          <div className="card-title">
            <span className="shield"><Icon name="shield" size={22} /></span>
            <h3>Patient Details</h3>
          </div>

          <label className="lbl" htmlFor="mrn-input">MRN (Read from Label)</label>
          <input
            id="mrn-input"
            className={`mrn ${mrn && !mrnOk ? "invalid" : ""}`}
            value={mrn}
            disabled={locked}
            onChange={(e) => onDraft(upload.id, e.target.value.toUpperCase())}
            placeholder="Type the MRN"
            autoComplete="off"
            spellCheck="false"
          />
          <p className="muted small">
            {upload.mrn_detected
              ? "Compare with the original. Correct it here if it is wrong."
              : "The MRN could not be read — check the original and type it in."}
          </p>

          <hr />

          <div className={`mstatus tone-${card.tone}`}>
            <span className="mstatus-ico">
              {card.tone === "busy" ? <span className="spinner" /> : <Icon name={card.tone === "good" ? "check" : "warning"} size={22} />}
            </span>
            <div className="mstatus-text">
              <div className="mstatus-label">Masking Status</div>
              <div className="mstatus-title">{card.title}</div>
              {card.sub && <div className="mstatus-sub">{card.sub}</div>}
            </div>
          </div>
          {upload.fields_found?.length > 0 && (
            <p className="muted small">Masked: {upload.fields_found.map((f) => f.replace("_", " ")).join(", ")}</p>
          )}
          {upload.note && upload.status !== "sent" && <div className="note warn">{upload.note}</div>}

          {isDuplicate && (
            <div className="dup-box">
              <div className="dup-title"><Icon name="warning" size={16} /> Duplicate record — not sent</div>
              <p>{upload.message}</p>
              <ol>
                <li>Delete that sheet in the main portal, then click <b>Submit again</b>, or</li>
                <li><b>Delete</b> this one and upload a different document.</li>
              </ol>
              {upload.sheet_id && (
                <a className="btn small" href={`${mainUrl}/sheets/${upload.sheet_id}`} target="_blank" rel="noreferrer">
                  Open existing sheet in main portal ↗
                </a>
              )}
            </div>
          )}
        </section>

        <section className="card actions-card">
          <h3>Actions</h3>

          {drawing && (
            <div className="note warn">
              Drag over the page to mark areas to black out ({pending.length} marked).
              <div className="row-btns">
                <button className="btn primary" disabled={!pending.length || working} onClick={applyBoxes}>
                  Apply black-out
                </button>
                <button className="btn ghost" onClick={() => { setDrawing(false); setPending([]); }}>Cancel</button>
              </div>
            </div>
          )}

          {upload.status === "sent" ? (
            <button className="btn primary glow block big" disabled>
              <Icon name="check" size={18} /> {submitLabel}
            </button>
          ) : (
            <button
              className="btn primary glow block big"
              disabled={testMode || !canSend || working}
              onClick={send}
              title={testMode ? "Test mode — nothing is sent" : undefined}
            >
              <Icon name="send" size={18} /> {submitLabel}
            </button>
          )}
          {testMode && <p className="muted small test-note">Test mode — nothing is sent. Use Download to check the result.</p>}

          <a className="btn block" href={originalUrl(upload)} target="_blank" rel="noreferrer">
            <Icon name="eye" size={18} /> View Original
          </a>
          <button
            className={`btn block${drawing ? " active" : ""}`}
            aria-pressed={drawing}
            disabled={locked || !upload.page_count}
            onClick={() => (drawing ? (setDrawing(false), setPending([])) : setDrawing(true))}
          >
            <Icon name="square" size={17} /> Blackout
          </button>
          <button className="btn block" disabled={locked || working} onClick={remove}>
            <Icon name="trash" size={18} /> Delete
          </button>
          <a
            className={`btn block${canDownload ? "" : " disabled"}`}
            aria-disabled={!canDownload}
            href={canDownload ? maskedUrl(upload) : undefined}
            download={canDownload ? `masked-${upload.file_name}` : undefined}
          >
            <Icon name="download" size={18} /> Download
          </a>

          {msg && <div className="note bad">{msg}</div>}
        </section>
      </aside>
    </>
  );
}
