import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

const frontendDir = fileURLToPath(new URL("./frontend/", import.meta.url));
const staticDir = fileURLToPath(new URL("./static/", import.meta.url));
const cacheDir = fileURLToPath(new URL("./temp/vite-cache/", import.meta.url));

export default defineConfig({
  root: frontendDir,
  cacheDir,
  plugins: [
    vue(),
    {
      name: "normalize-html-line-endings",
      transformIndexHtml: {
        order: "pre",
        handler: (html) => html.replace(/\r\n?/g, "\n"),
      },
    },
  ],
  base: "/static/",
  build: {
    outDir: staticDir,
    emptyOutDir: true,
    assetsDir: "assets",
    rollupOptions: {
      input: {
        dashboard: fileURLToPath(new URL("./frontend/index.html", import.meta.url)),
        operator: fileURLToPath(new URL("./frontend/operator.html", import.meta.url)),
      },
    },
  },
});
