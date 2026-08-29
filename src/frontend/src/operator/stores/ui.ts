import { defineStore } from "pinia";
import type { OperatorRoute } from "../types";

const ROUTES: OperatorRoute[] = ["run", "jolt", "ephemeris", "gmat", "components"];
const routeFromHash = (): OperatorRoute => {
  const route = window.location.hash.slice(1).split(/[?&]/)[0] as OperatorRoute;
  return ROUTES.includes(route) ? route : "run";
};

export const useOperatorUiStore = defineStore("operatorUi", {
  state: () => ({
    route: routeFromHash(),
    logsOpen: localStorage.getItem("cde2.operator.logsOpen.v1") === "true",
    advanced: JSON.parse(localStorage.getItem("cde2.operator.advanced.v1") || "{}") as Record<string, boolean>,
  }),
  actions: {
    setRoute(route: OperatorRoute) {
      this.route = route;
      if (window.location.hash !== `#${route}`) window.location.hash = route;
    },
    syncRoute() { this.route = routeFromHash(); },
    toggleLogs(force?: boolean) {
      this.logsOpen = force ?? !this.logsOpen;
      localStorage.setItem("cde2.operator.logsOpen.v1", String(this.logsOpen));
    },
    toggleAdvanced(key: string) {
      this.advanced[key] = !this.advanced[key];
      localStorage.setItem("cde2.operator.advanced.v1", JSON.stringify(this.advanced));
    },
  },
});
