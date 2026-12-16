import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { tellPortal } from "./embed";
import "./styles.css";

tellPortal("loaded");

createRoot(document.getElementById("root")).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
