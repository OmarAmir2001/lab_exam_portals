// The kiosk is built into the lab master and served by its portal port: same origin, no CDN,
// nothing inlined (the CSP allows only 'self'), no source maps on student PCs.
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  base: "/",
  build: {
    outDir: "../master/src/master/web/kiosk",
    emptyOutDir: true,
    assetsInlineLimit: 0,
    modulePreload: { polyfill: false },
    sourcemap: false,
    target: "es2022",
  },
  server: {
    // `npm run dev`: point at a running master's portal port (the PC must be a seat in lab.yaml).
    proxy: { "/api": process.env.KIOSK_MASTER ?? "http://127.0.0.1:18101" },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["src/test-setup.ts"],
    css: false,
  },
});
