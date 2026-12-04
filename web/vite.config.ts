import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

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
