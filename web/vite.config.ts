import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const REACT_PACKAGE = /node_modules\/(\.pnpm\/)?(react|react-dom|scheduler)[@/]/;

/** Keep React in its own chunk and the other dependencies in a second, each under 500 kB. */
function vendorChunk(id: string): string | undefined {
  if (!id.includes("node_modules")) {
    return undefined;
  }
  return REACT_PACKAGE.test(id) ? "react" : "vendor";
}

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": "/src",
    },
  },
  build: {
    outDir: "../src/stams/web/dist",
    emptyOutDir: true,
    rollupOptions: {
      output: {
        manualChunks: vendorChunk,
      },
    },
  },
  server: {
    proxy: {
      // Leave changeOrigin off: the API refuses requests whose Origin differs from Host.
      "/api": { target: "http://127.0.0.1:8730", ws: true },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
