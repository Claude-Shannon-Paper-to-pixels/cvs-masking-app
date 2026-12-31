import { useCallback, useEffect, useRef, useState } from "react";
import { getConfig, getMe, listUploads, originalUrl, sendUpload } from "./api";
import { embedded, tellPortal } from "./embed";
import { Icon, Logo } from "./icons";
import MaskingTab from "./MaskingTab";
import { initials, statusOf } from "./shared";

const THEME_KEY = "mg_theme";

// Dark is the default (index.html sets it before first paint); staff can switch
// to light and the choice is remembered on that device. Inside the main portal it
// follows the device setting, like the portal does, and nothing is remembered.
function useTheme() {
  const [theme, setTheme] = useState(() =>
    document.documentElement.dataset.theme === "light" ? "light" : "dark",
  );
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    if (embedded) return;
    try {
      localStorage.setItem(THEME_KEY, theme);
    } catch {
      /* storage blocked — the choice just isn't remembered */
    }
  }, [theme]);
  return [theme, setTheme];
}

export default function App() {
  const [me, setMe] = useState(null);
  const [authError, setAuthError] = useState("");
  const [mainUrl, setMainUrl] = useState("");
  const [tab, setTab] = useState("masking");
  const [theme, setTheme] = useTheme();

  useEffect(() => {
    getConfig().then((c) => setMainUrl(c.main_app_url)).catch(() => {});
    getMe()
      .then((m) => {
        setMe(m);
        setMainUrl(m.main_app_url);
        tellPortal("ready");
      })
      .catch((e) => {
        setAuthError(e.message);
        if (e.status !== 401) tellPortal("portal-unreachable"); // 401: api.js told it
      });
  }, []);

  if (authError) {
    return (
      <div className="center-card card">
        <h2>Please open Upload from the main portal</h2>
        <p>
          The Masking Application uses your main portal login. Log in there and
          click <b>Upload</b> — you'll be brought here automatically.
        </p>
        <p className="muted">{authError}</p>
        {mainUrl && (
          <a className="btn primary glow" href={mainUrl} target="_top">
            Go to main portal
          </a>
        )}
      </div>
    );
  }
  if (!me) return <div className="center-card card">Loading…</div>;

  return (
    <div className={`shell${embedded ? " embedded" : ""}`}>
      <header className="topbar">
        {/* Inside the portal its own header already shows brand, department and user. */}
        {!embedded && (
          <div className="brand">
            <span className="logo"><Logo size={32} /></span>
            <span className="wordmark">Med<span>Max</span></span>
          </div>
        )}
        <nav className="tabs" aria-label="Sections">
          <button className={tab === "masking" ? "on" : ""} onClick={() => setTab("masking")}>
            Masking
          </button>
          <button className={tab === "history" ? "on" : ""} onClick={() => setTab("history")}>
            <Icon name="cloud" size={20} /> Uploads
          </button>
        </nav>
        {!embedded && (
          <div className="who">
            <span className="dept"><Icon name="hospital" size={14} />{me.user.department_label}</span>
            <UserMenu me={me} theme={theme} onTheme={setTheme} />
          </div>
        )}
      </header>
      {me.test_mode && (
        <div className="test-banner">
          <b>TEST MODE</b> — try the masking on your own PDFs. Not connected to any portal;
          nothing is sent anywhere. Download the masked PDF to review the result.
        </div>
      )}
      {/* The masking screen stays mounted so a half-done batch, selection and
          zoom survive a look at the Uploads tab. */}
      <MaskingTab me={me} active={tab === "masking"} />
      {tab === "history" && <HistoryTab me={me} />}
    </div>
  );
}

// The "MK" avatar: who is signed in, light/dark, back to portal, sign out.
function UserMenu({ me, theme, onTheme }) {
  const [open, setOpen] = useState(false);
  const ref = useRef(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e) => !ref.current?.contains(e.target) && setOpen(false);
    const onKey = (e) => e.key === "Escape" && setOpen(false);
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="user-menu" ref={ref}>
      <button
        className="avatar"
        onClick={() => setOpen((o) => !o)}
        aria-haspopup="menu"
        aria-expanded={open}
        title={me.user.full_name}
      >
        {initials(me.user.full_name)}
      </button>
      {open && (
        <div className="menu card" role="menu">
          <div className="menu-head">
            <b>{me.user.full_name}</b>
            <span className="muted small">{me.user.department_label}</span>
            <span className="muted small">Patient details stay on this server.</span>
          </div>
          <button role="menuitem" className="menu-item" onClick={() => onTheme(theme === "dark" ? "light" : "dark")}>
            <Icon name={theme === "dark" ? "sun" : "moon"} size={16} />
            {theme === "dark" ? "Light mode" : "Dark mode"}
          </button>
          {!me.test_mode && (
            <>
              <a role="menuitem" className="menu-item" href={`${me.main_app_url}/sheets`}>
                <Icon name="back" size={16} /> Back to main portal
              </a>
              <a role="menuitem" className="menu-item" href="/logout">
                <Icon name="logout" size={16} /> Sign out
              </a>
            </>
          )}
        </div>
      )}
    </div>
  );
}

// ── Uploads (history) ────────────────────────────────────────────────────────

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
        <div className="table-wrap card">
          <table>
            <thead>
              <tr><th>Uploaded</th><th>File</th><th>MRN</th><th>By</th><th>Status</th><th /></tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const st = statusOf(r.status);
                return (
                  <tr key={r.id}>
                    <td>{new Date(r.created_at * 1000).toLocaleString()}</td>
                    <td>{r.file_name}</td>
                    <td className="mono">{r.mrn || "—"}</td>
                    <td>{r.user_name}</td>
                    <td>
                      <span className={`status tone-${st.tone}`}><i className="dot" />{st.label}</span>
                      {r.message && <div className="muted small">{r.message}</div>}
                    </td>
                    <td className="row-actions">
                      {!r.purged && <a href={originalUrl(r)} target="_blank" rel="noreferrer">Original</a>}
                      {r.status === "send_failed" && r.mine && <button className="btn small" onClick={() => retry(r.id)}>Retry send</button>}
                      {r.status === "duplicate" && r.mine && !r.purged && <button className="btn small" onClick={() => retry(r.id)}>Submit again</button>}
                      {r.status === "duplicate" && r.sheet_id && (
                        <a href={`${me.main_app_url}/sheets?highlight=${r.sheet_id}`} target="_blank" rel="noreferrer">Existing sheet ↗</a>
                      )}
                      {r.purged && <span className="muted small">files deleted</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </main>
  );
}
