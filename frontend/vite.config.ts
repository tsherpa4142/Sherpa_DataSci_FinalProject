/// <reference types="vitest/config" />
import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";
const root = fileURLToPath(new URL("../", import.meta.url));
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, root, "");
  return {
    plugins: [react()],
    server: {
      host: "127.0.0.1",
      port: 5181,
      strictPort: true,
      proxy: {
        "/api": {
          target: "http://127.0.0.1:" + (env.REVIEW_API_PORT || "8011"),
          timeout: 45 * 60 * 1000,
          proxyTimeout: 45 * 60 * 1000,
          configure(proxy) {
            proxy.on("proxyReq", (request) => {
              if (env.REVIEW_API_KEY) request.setHeader("X-API-Key", env.REVIEW_API_KEY);
            });
          },
        },
      },
    },
    test: {
      environment: "jsdom",
      setupFiles: ["./src/test/setup.ts"],
      execArgv: ["--no-experimental-webstorage"],
    },
  };
});
