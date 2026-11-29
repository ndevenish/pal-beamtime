import { execSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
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

/**
 * GemmiMol's gemmi.js (src/molview) fetches `gemmi.wasm` relative to the
 * page, with no option to say where it is, so serve it at /gemmi.wasm in
 * development and put it there in the build.
 */
function gemmiWasm(): Plugin {
  const file = resolve(import.meta.dirname, "node_modules/gemmimol/vendor/wasm/gemmi.wasm");
  return {
    name: "pal-gemmi-wasm",
    configureServer(server) {
      server.middlewares.use("/gemmi.wasm", (_req, res) => {
        res.setHeader("Content-Type", "application/wasm");
        res.end(readFileSync(file));
      });
    },
    generateBundle() {
      this.emitFile({ type: "asset", fileName: "gemmi.wasm", source: readFileSync(file) });
    },
  };
}

// The build goes inside the Python package, where `pal serve` finds it.
export default defineConfig({
  plugins: [react(), buildId(), gemmiWasm()],
  // Moorhen resolves its worker, WASM and styles by URL at runtime.
  publicDir: resolve(import.meta.dirname, "node_modules/moorhen/public"),
  // diffrant is the lib/diffrant submodule, compiled from source (its
  // components import their own CSS), so its dist/ never needs rebuilding.
  resolve: {
    alias: [
      {
        find: /^diffrant$/,
        replacement: resolve(import.meta.dirname, "lib/diffrant/src/diffrant/index.ts"),
      },
    ],
  },
  build: {
    outDir: "../src/pal/web/dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 2000,
    rolldownOptions: {
      // molview.html: the structure viewer, its own page (src/molview/main.ts)
      input: {
        main: resolve(import.meta.dirname, "index.html"),
        molview: resolve(import.meta.dirname, "molview.html"),
        moorhen: resolve(import.meta.dirname, "moorhen.html"),
        GTP: resolve(import.meta.dirname, "GTP.html"),
      },
    },
  },
  server: {
    // Only reached through `pal serve --dev`, which serves /api itself and
    // passes pages and hot reload through from here: open pal, not Vite.
    // Bind IPv4 explicitly: Node resolves "localhost" to ::1 on some hosts,
    // which pal can't reach. pal's --vite-url defaults to this address.
    // The top-level page, preview iframe and Coot worker all need isolation.
    headers: {
      "Cross-Origin-Opener-Policy": "same-origin",
      "Cross-Origin-Embedder-Policy": "require-corp",
    },
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
  },
});
