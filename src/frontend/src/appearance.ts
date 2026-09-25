import { computed, reactive } from "vue";
import { SCENE_PALETTES, type ScenePalette, type ThemeName } from "./domain/visualTheme";

export type { ThemeName } from "./domain/visualTheme";
export type TransparencyMode = "normal" | "reduced";

// The inline boot script in index.html/operator.html reads the same keys so
// the first paint already uses the stored theme.
export const THEME_STORAGE_KEY = "cde2.theme";
export const TRANSPARENCY_STORAGE_KEY = "cde2.transparency";
const SYSTEM_REDUCED_QUERY = "(prefers-reduced-transparency: reduce), (prefers-contrast: more)";

function readStorage(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Private or blocked storage only loses persistence, not the live choice.
  }
}

function storedTheme(): ThemeName {
  return readStorage(THEME_STORAGE_KEY) === "light" ? "light" : "dark";
}

function storedTransparency(): TransparencyMode {
  const value = readStorage(TRANSPARENCY_STORAGE_KEY);
  if (value === "normal" || value === "reduced") return value;
  return window.matchMedia(SYSTEM_REDUCED_QUERY).matches ? "reduced" : "normal";
}

export const appearance = reactive({
  theme: storedTheme(),
  transparency: storedTransparency(),
});

export const scenePalette = computed<ScenePalette>(() => SCENE_PALETTES[appearance.theme]);

export function applyAppearance(): void {
  const root = document.documentElement;
  root.dataset.theme = appearance.theme;
  root.dataset.transparency = appearance.transparency;
}

export function setTheme(theme: ThemeName): void {
  appearance.theme = theme;
  writeStorage(THEME_STORAGE_KEY, theme);
  applyAppearance();
}

export function setTransparency(mode: TransparencyMode): void {
  appearance.transparency = mode;
  writeStorage(TRANSPARENCY_STORAGE_KEY, mode);
  applyAppearance();
}

function reloadFromStorage(): void {
  appearance.theme = storedTheme();
  appearance.transparency = storedTransparency();
  applyAppearance();
}

/** Applies the stored appearance and follows changes made in other same-origin windows. */
export function initializeAppearance(): () => void {
  reloadFromStorage();
  const onStorage = (event: StorageEvent): void => {
    if (event.key === null || event.key === THEME_STORAGE_KEY || event.key === TRANSPARENCY_STORAGE_KEY) reloadFromStorage();
  };
  const systemQuery = window.matchMedia(SYSTEM_REDUCED_QUERY);
  const onSystemChange = (): void => {
    if (readStorage(TRANSPARENCY_STORAGE_KEY) == null) reloadFromStorage();
  };
  window.addEventListener("storage", onStorage);
  systemQuery.addEventListener("change", onSystemChange);
  return () => {
    window.removeEventListener("storage", onStorage);
    systemQuery.removeEventListener("change", onSystemChange);
  };
}
