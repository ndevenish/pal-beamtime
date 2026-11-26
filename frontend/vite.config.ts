import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

/**
 * Stamp a build id into index.html. `pal serve` reports the id of the
 * index.html it is serving in /api/version, and an open page whose own id
 * differs reloads itself, so a rebuild mid-shift reaches every open tab.
 */
function buildId(): Plugin {
  const id = new Date().toISOString().replace(/[-:.]/g, "");
  return {
    name: "pal-build-id",
    apply: "build",
    transformIndexHtml: () => [
      { tag: "meta", attrs: { name: "pal-build", content: id }, injectTo: "head" },
    ],
  };
}

// Everything `pal serve` answers itself rather than handing to the frontend
// (keep in step with SERVER_PREFIXES in src/pal/web/app.py)
const PAL = "http://127.0.0.1:8000";
const serverPaths = ["/api", "/dcserver", "/expeye", "/docs", "/openapi.json"];

// The build goes inside the Python package, where `pal serve` finds it.
export default defineConfig({
  plugins: [react(), buildId()],
  build: {
    outDir: "../src/pal/web/dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 2000,
  },
  server: {
    // `npm run dev` with `pal serve` on :8000 (e.g. on `pal demo` data).
    // Reachable from other machines by IP; add `allowedHosts` for hostnames.
    host: "0.0.0.0",
    port: 9401,
    proxy: Object.fromEntries(serverPaths.map((p) => [p, PAL])),
  },
});
