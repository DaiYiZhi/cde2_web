import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

const frontendDir = fileURLToPath(new URL("./", import.meta.url));
const buildDir = fileURLToPath(new URL("../../temp/build/frontend/", import.meta.url));
const cacheDir = fileURLToPath(new URL("../../temp/vite-cache/", import.meta.url));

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
    outDir: buildDir,
    emptyOutDir: true,
    assetsDir: "assets",
    rollupOptions: {
      input: {
        dashboard: fileURLToPath(new URL("./index.html", import.meta.url)),
        operator: fileURLToPath(new URL("./operator.html", import.meta.url)),
      },
    },
  },
});
