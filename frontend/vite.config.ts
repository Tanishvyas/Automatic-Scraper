import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `npm run dev` serves the app on :5173 and forwards /api to the Python server on :8000.
// `npm run build` writes the finished app into tender_scraper/web, which the Python server serves.
export default defineConfig({
  plugins: [react()],
  build: { outDir: "../tender_scraper/web", emptyOutDir: true },
  server: { proxy: { "/api": "http://localhost:8000" } },
});
