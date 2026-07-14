import { defineStore } from "pinia";
import type { EventEnvelope, LogEntry } from "../types";
import { getLogs, normalizeLogEntry } from "../transport";

const MAX_LOGS = 5_000;

export const useOperatorLogsStore = defineStore("operatorLogs", {
  state: () => ({
    entries: [] as LogEntry[],
    nextSeq: 0,
    dropped: 0,
    query: "",
    processFilter: "all",
    loading: false,
  }),
  getters: {
    processes: (state) => [...new Set(state.entries.map((entry) => entry.process).filter(Boolean) as string[])].sort(),
    filtered: (state) => {
      const needle = state.query.trim().toLocaleLowerCase();
      return state.entries.filter((entry) => (state.processFilter === "all" || entry.process === state.processFilter) && (!needle || entry.message.toLocaleLowerCase().includes(needle)));
    },
  },
  actions: {
    append(entries: LogEntry[]) {
      if (!entries.length) return;
      const seen = new Set(this.entries.map((entry) => entry.seq));
      for (const entry of entries) if (!seen.has(entry.seq)) this.entries.push(entry);
      this.entries.sort((left, right) => left.seq - right.seq);
      if (this.entries.length > MAX_LOGS) this.entries.splice(0, this.entries.length - MAX_LOGS);
      this.nextSeq = Math.max(this.nextSeq, ...entries.map((entry) => entry.seq));
    },
    async load() {
      this.loading = true;
      try {
        const response = await getLogs();
        this.entries = [];
        this.append(response.entries || []);
        this.nextSeq = response.nextSeq || this.nextSeq;
        this.dropped = response.dropped || 0;
      } finally { this.loading = false; }
    },
    applyEvent(event: EventEnvelope) {
      if (event.type !== "log" && event.type !== "logs") return;
      const payload = event.payload as { entries?: LogEntry[]; entry?: LogEntry; dropped?: number } | LogEntry;
      if ("entries" in payload && payload.entries) this.append(payload.entries.map((entry) => normalizeLogEntry(entry, event.seq)));
      else if ("entry" in payload && payload.entry) this.append([normalizeLogEntry(payload.entry, event.seq)]);
      else if ("message" in payload || "line" in payload) this.append([normalizeLogEntry(payload, event.seq)]);
      if ("dropped" in payload && typeof payload.dropped === "number") this.dropped = payload.dropped;
    },
    clear() { this.entries = []; },
  },
});
