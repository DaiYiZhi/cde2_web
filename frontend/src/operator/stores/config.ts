import { defineStore } from "pinia";
import { cloneConfig, EMPTY_CONFIG, normalizeConfig, type BootstrapResponse, type CommandSpec, type PreviewBundle, type ValidationIssue } from "../types";
import { OperatorApiError, previewConfig, saveConfig } from "../transport";

let previewTimer = 0;
let previewController: AbortController | null = null;
let previewGeneration = 0;

function emptyPreview(): PreviewBundle {
  return { commands: [], previewHash: "", issues: [] };
}

export const useOperatorConfigStore = defineStore("operatorConfig", {
  state: () => ({
    revision: 0,
    draft: cloneConfig(EMPTY_CONFIG),
    saved: cloneConfig(EMPTY_CONFIG),
    preview: emptyPreview(),
    hydrated: false,
    dirty: false,
    previewing: false,
    saving: false,
    error: "",
    dashboardUrl: "",
    lastPreviewInput: "",
  }),
  getters: {
    issuesFor: (state) => (path: string): ValidationIssue[] => state.preview.issues.filter((issue) => issue.path === path || issue.path.startsWith(`${path}.`) || issue.path.startsWith(`${path}[`)),
    commandFor: (state) => (kinds: string | string[]): CommandSpec | undefined => {
      const candidates = Array.isArray(kinds) ? kinds : [kinds];
      return state.preview.commands.find((command) => candidates.includes(command.kind));
    },
    canRun: (state) => state.hydrated && !state.saving && !state.previewing && state.preview.issues.length === 0 && Boolean(state.preview.previewHash),
  },
  actions: {
    hydrate(data: BootstrapResponse) {
      this.revision = data.revision;
      this.draft = normalizeConfig(data.config);
      this.saved = normalizeConfig(data.config);
      this.preview = data.previews || emptyPreview();
      this.dashboardUrl = data.dashboardUrl || "";
      this.lastPreviewInput = JSON.stringify(this.draft);
      this.dirty = false;
      this.error = "";
      this.hydrated = true;
    },
    applyServerUpdate(data: { revision: number; config: unknown; previews?: PreviewBundle; dashboardUrl?: string }) {
      this.revision = data.revision;
      Object.assign(this.draft, normalizeConfig(data.config));
      this.saved = normalizeConfig(data.config);
      if (data.previews) this.preview = data.previews;
      if (data.dashboardUrl) this.dashboardUrl = data.dashboardUrl;
      this.lastPreviewInput = JSON.stringify(this.draft);
      this.dirty = false;
      this.error = "";
    },
    changed() {
      if (!this.hydrated) return;
      const fingerprint = JSON.stringify(this.draft);
      this.dirty = fingerprint !== JSON.stringify(this.saved);
      if (fingerprint === this.lastPreviewInput) return;
      this.schedulePreview(fingerprint);
    },
    schedulePreview(fingerprint?: string) {
      window.clearTimeout(previewTimer);
      previewController?.abort();
      this.lastPreviewInput = fingerprint ?? JSON.stringify(this.draft);
      const generation = ++previewGeneration;
      this.previewing = true;
      previewTimer = window.setTimeout(async () => {
        previewController = new AbortController();
        try {
          const result = await previewConfig(cloneConfig(this.draft), previewController.signal);
          if (generation !== previewGeneration) return;
          this.preview = { commands: result.commands || [], previewHash: result.previewHash || "", issues: result.issues || [] };
          // Preview is read-only with respect to editor state.  Applying the
          // server's normalized config here would erase invalid text before a
          // user can correct it and would remove intentionally blank list rows.
          // Canonical values are applied only after an explicit save.
          this.error = "";
        } catch (error) {
          if (error instanceof DOMException && error.name === "AbortError") return;
          if (generation !== previewGeneration) return;
          if (error instanceof OperatorApiError) {
            this.preview.issues = error.issues;
            this.error = error.message;
          } else this.error = error instanceof Error ? error.message : String(error);
        } finally {
          if (generation === previewGeneration) this.previewing = false;
        }
      }, 300);
    },
    async save() {
      if (!this.hydrated || this.saving) return false;
      this.saving = true;
      this.error = "";
      try {
        const data = await saveConfig(this.revision, cloneConfig(this.draft));
        this.revision = data.revision;
        Object.assign(this.draft, normalizeConfig(data.config));
        this.saved = normalizeConfig(data.config);
        this.preview = data.previews || this.preview;
        this.dashboardUrl = data.dashboardUrl || this.dashboardUrl;
        this.lastPreviewInput = JSON.stringify(this.draft);
        this.dirty = false;
        return true;
      } catch (error) {
        if (error instanceof OperatorApiError) {
          this.preview.issues = error.issues;
          this.error = error.status === 409 ? "配置已在另一个窗口中更新，请重新载入。" : error.message;
        } else this.error = error instanceof Error ? error.message : String(error);
        return false;
      } finally {
        this.saving = false;
      }
    },
  },
});
