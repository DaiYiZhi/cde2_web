import { createApp } from "vue";
import { createPinia } from "pinia";
import App from "./App.vue";
import { initializeAppearance } from "./appearance";
import "./styles.css";

initializeAppearance();

const query = new URLSearchParams(window.location.search);
if (query.get("viewer") === "1") document.documentElement.classList.add("viewer-mode");
if (query.has("v") && window.history && window.history.replaceState) {
  const cleanUrl = new URL(window.location.href);
  cleanUrl.searchParams.delete("v");
  window.history.replaceState(null, document.title, cleanUrl.pathname + cleanUrl.search + cleanUrl.hash);
}

createApp(App).use(createPinia()).mount("#app");
