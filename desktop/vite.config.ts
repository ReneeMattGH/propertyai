import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  root: ".",
  base: "./",
  plugins: [react()],
  build: {
    outDir: "dist/renderer",
    emptyOutDir: true,
    rollupOptions: { input: { main: "index.html", harness: "harness.html" } },
  },
  server: { port: 5173, strictPort: true },
  test: { include: ["test/**/*.test.ts"], environment: "node" },
});
