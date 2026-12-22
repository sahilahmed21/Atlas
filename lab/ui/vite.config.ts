import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  // `npm run dev` only; the built app is served by the Lab itself.
  server: { proxy: { "/api": "http://127.0.0.1:8400" } },
});
