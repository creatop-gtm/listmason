import { fileURLToPath } from "node:url";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

// DEMO=1 builds the browser demo: the same app, with src/demo/api.ts answering instead of the
// server, and src/demo/main.tsx adding the line that says it is a demo.
const demo = (): Plugin => ({
  name: "listmason-demo",
  enforce: "pre",
  resolveId: (source, importer) =>
    source === "./api" && importer && !importer.includes("/src/demo/") ? fileURLToPath(new URL("./src/demo/api.ts", import.meta.url)) : null,
  // The app asks about a full run every two seconds, which is right for thousands of rows. The demo has 16, and is there to be watched.
  transform(code, id) {
    if (!id.endsWith("/src/App.tsx")) return null;
    const slow = "fullRun ? 2000 : 800";
    if (!code.includes(slow)) this.error("The demo looks for the live timer in App.tsx, and it has changed");
    return { code: code.replace(slow, "350"), map: null };
  },
  transformIndexHtml: { order: "pre", handler: (html) => html.replace("/src/main.tsx", "/src/demo/main.tsx")
    .replace("<title>ListMason</title>", '<title>ListMason demo</title>\n    <meta name="description" content="ListMason in your browser, with made-up data. Nothing to install and no account." />\n    <link rel="canonical" href="https://demo.listmason.dev/" />\n    <meta property="og:type" content="website" />\n    <meta property="og:site_name" content="ListMason" />\n    <meta property="og:url" content="https://demo.listmason.dev/" />\n    <meta property="og:title" content="Try ListMason in your browser" />\n    <meta property="og:description" content="The real app, with made-up data. Nothing to install and no account." />\n    <meta property="og:image" content="https://listmason.dev/share.png" />\n    <meta property="og:image:width" content="1200" />\n    <meta property="og:image:height" content="630" />\n    <meta name="twitter:card" content="summary_large_image" />') },
});

// Built into dist/, which `listmason open` serves. In dev, API calls go to a
// running `listmason open --port 8765`.
export default defineConfig({
  plugins: [react(), process.env.DEMO === "1" && demo()],
  base: "./",
  build: { outDir: process.env.DEMO === "1" ? "../../../demo/web/dist" : "dist", emptyOutDir: true, chunkSizeWarningLimit: 900 },
  server: { proxy: { "/api": "http://127.0.0.1:8765" } },
});
