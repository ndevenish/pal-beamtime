import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The build goes inside the Python package, where `pal serve` finds it.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../src/pal/web/dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 2000,
  },
  server: {
    // `npm run dev` with `pal serve` on :8000 (e.g. on `pal demo` data)
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
});
