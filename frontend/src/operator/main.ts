import { createApp } from "vue";
import { createPinia } from "pinia";
import OperatorApp from "./OperatorApp.vue";
import { initializeAuth } from "./transport";
import "./styles.css";

initializeAuth();
createApp(OperatorApp).use(createPinia()).mount("#operator-app");
