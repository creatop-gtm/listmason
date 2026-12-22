import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/inter";
import "@cloudflare/kumo/styles/standalone";
import "react-data-grid/lib/styles.css";
import "../styles.css";
import "./demo.css";
import { Demo } from "./Demo";

// Every visit starts on the same view: the columns worth reading first, the rest one click away.
try {
  for (const key of Object.keys(localStorage)) if (key.startsWith("listmason:")) localStorage.removeItem(key);
  localStorage.setItem("listmason:view:plastics-makers", JSON.stringify({ hidden: ["in:domain", "in:company_linkedin", "in:employees", "website"], pinned: null, order: [], fields: [] }));
} catch { /* private window */ }

createRoot(document.getElementById("root")!).render(<StrictMode><Demo /></StrictMode>);
