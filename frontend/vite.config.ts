import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Production build is written into the Python package so `hybrid web` works with no Node installed.
export default defineConfig({
  plugins: [react()],
  base: "/",
  build: { outDir: "../src/hybriddev/web", emptyOutDir: true },
  server: { port: 5173, proxy: { "/api": { target: "http://127.0.0.1:8765", ws: true } } },
  test: { environment: "node" },
});
