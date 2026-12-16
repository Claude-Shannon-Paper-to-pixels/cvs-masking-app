// Thin client for the Masking Application backend (same origin; session cookie).
import { tellPortal } from "./embed";

async function request(path, options = {}) {
  const res = await fetch(path, { credentials: "same-origin", ...options });
  if (res.status === 204) return null;
  let body = null;
  try {
    body = await res.json();
  } catch {
    /* non-JSON */
  }
  if (!res.ok) {
    const err = new Error(
      (body && (typeof body.detail === "string" ? body.detail : body.detail?.message)) ||
        `HTTP ${res.status}`,
    );
    err.status = res.status;
    if (res.status === 401) tellPortal("signed-out");
    throw err;
  }
  return body;
}

const json = (method, body) => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const getConfig = () => request("/api/config");
export const getMe = () => request("/api/me");
export const getUpload = (id) => request(`/api/uploads/${id}`);
export const listUploads = (scope = "dept") => request(`/api/uploads?scope=${scope}`);
export const setMrn = (id, mrn) => request(`/api/uploads/${id}`, json("PATCH", { mrn }));
export const addBoxes = (id, boxes) => request(`/api/uploads/${id}/boxes`, json("POST", { boxes }));
export const sendUpload = (id) => request(`/api/uploads/${id}/send`, { method: "POST" });
export const removeUpload = (id) => request(`/api/uploads/${id}`, { method: "DELETE" });

export function uploadFiles(files) {
  const form = new FormData();
  for (const f of files) form.append("files", f);
  return request("/api/uploads", { method: "POST", body: form });
}

export const maskedUrl = (u) => `/api/uploads/${u.id}/masked.pdf?v=${u.page_count}-${(u.extra_boxes || []).length}`;
export const originalUrl = (u) => `/api/uploads/${u.id}/original.pdf`;
