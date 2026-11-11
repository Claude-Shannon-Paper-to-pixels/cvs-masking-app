// Small things used by more than one screen.

export const MRN_RE = /^[A-Za-z0-9-]{2,20}$/;

// Statuses a document can be sent from (same rule as the backend's /send).
export const SENDABLE = new Set(["ready", "send_failed", "duplicate"]);
// Most documents submitted in one go. The portal extracts one document at a
// time, so a big batch just queues up; it asked for a cap (20 to start with).
export const MAX_BATCH = 20;

// Statuses the server is still working on (polled until they change).
export const LIVE = new Set(["masking", "sending"]);

// tone: busy | warn | bad | good — drives the colour of the small status label.
export const STATUS = {
  masking: { label: "Masking…", tone: "busy" },
  ready: { label: "Ready to check", tone: "good" },
  blocked: { label: "Needs black-out", tone: "bad" },
  error: { label: "Masking failed", tone: "bad" },
  sending: { label: "Sending…", tone: "busy" },
  sent: { label: "Sent ✓", tone: "good" },
  send_failed: { label: "Send failed", tone: "bad" },
  duplicate: { label: "Duplicate", tone: "warn" },
};

export const statusOf = (s) => STATUS[s] || { label: s, tone: "" };

// The MRN as staff currently see it: what they typed, else what was read.
export const mrnOf = (row) => (row.mrnEdit ?? row.mrn ?? "").trim();

export function initials(name = "") {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "?";
  const first = parts[0][0];
  const last = parts.length > 1 ? parts[parts.length - 1][0] : "";
  return (first + last).toUpperCase();
}
