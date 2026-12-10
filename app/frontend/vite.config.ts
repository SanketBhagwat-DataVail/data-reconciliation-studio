import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Built into app/static, which FastAPI serves. `npm run dev` proxies the API to a
// local uvicorn on :8000.
export default defineConfig({
  plugins: [react()],
  build: { outDir: "../static", emptyOutDir: true },
  server: { proxy: { "/api": "http://localhost:8000" } },
});
