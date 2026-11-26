import { fileURLToPath, URL } from "node:url";

import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  // Served behind nginx at /redhat-dashboard/ on the rack, never at the domain root -- every
  // asset URL Vite emits into index.html must carry that prefix or the browser requests
  // /assets/... at the root, which is a different app's nginx location entirely.
  base: process.env.VITE_BASE_PATH ?? "/redhat-dashboard/",
  plugins: [react()],
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  server: {
    port: 5173,
    strictPort: true,
  },
  test: {
    globals: true,
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    css: false,
  },
});
