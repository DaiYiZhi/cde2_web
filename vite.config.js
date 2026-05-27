import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";

export default defineConfig({
  root: "frontend",
  plugins: [vue()],
  base: "/static/",
  build: {
    outDir: "../static",
    emptyOutDir: false,
    assetsDir: "assets",
  },
});
