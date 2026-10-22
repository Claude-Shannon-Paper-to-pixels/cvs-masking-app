import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev: the UI runs on :5175 and proxies the Masking Application API (:8100), so
// the session cookie is same-origin. Production: FastAPI serves the built dist/.
const API = "http://127.0.0.1:8100";

export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
    port: 5175,
    proxy: {
      "/api": API,
      "/launch": API,
      "/logout": API,
    },
  },
});
