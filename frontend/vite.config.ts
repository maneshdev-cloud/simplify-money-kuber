import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const apiProxyTarget = process.env.VITE_API_PROXY || "http://127.0.0.1:8020";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/health": apiProxyTarget,
      "/users": apiProxyTarget,
      "/purchases": apiProxyTarget,
      "/sips": apiProxyTarget,
      "/chat": apiProxyTarget,
      "/docs": apiProxyTarget,
      "/openapi.json": apiProxyTarget,
    },
  },
});
