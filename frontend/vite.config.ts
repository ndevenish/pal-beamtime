import { execSync } from "node:child_process";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

/**
 * Stamp a build id into index.html. `pal serve` reports the id of the
 * index.html it is serving in /api/version, and an open page whose own id
 * differs reloads, so a rebuild mid-shift reaches every open tab. The git
 * commit it was built from goes in too, for the footer.
 */
function buildId(): Plugin {
  const id = new Date().toISOString().replace(/[-:.]/g, "");
  let commit = "unknown";
  try {
    commit = execSync("git describe --always --dirty", { encoding: "utf8" }).trim();
  } catch {
    // Not a git checkout
  }
  return {
    name: "pal-build-id",
    apply: "build",
    transformIndexHtml: () => [
      { tag: "meta", attrs: { name: "pal-build", content: id }, injectTo: "head" },
      { tag: "meta", attrs: { name: "pal-commit", content: commit }, injectTo: "head" },
    ],
  };
}

// The build goes inside the Python package, where `pal serve` finds it.
export default defineConfig({
  plugins: [react(), buildId()],
  build: {
    outDir: "../src/pal/web/dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 2000,
  },
  server: {
    // Only reached through `pal serve --dev`, which serves /api itself and
    // passes pages and hot reload through from here: open pal, not Vite.
    // Bind IPv4 explicitly: Node resolves "localhost" to ::1 on some hosts,
    // which pal can't reach. pal's --vite-url defaults to this address.
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
  },
});
