import { computed, reactive } from "vue";
import { SCENE_PALETTES, type ScenePalette, type ThemeName } from "./domain/visualTheme";

export type { ThemeName } from "./domain/visualTheme";
export type TransparencyMode = "normal" | "reduced";

// The inline boot script in index.html/operator.html reads the same keys so
// the first paint already uses the stored appearance.
export const THEME_STORAGE_KEY = "cde2.theme";
export const TRANSPARENCY_STORAGE_KEY = "cde2.transparency";
export const GLASS_OPACITY_STORAGE_KEY = "cde2.glassOpacity";
export const GLASS_BLUR_STORAGE_KEY = "cde2.glassBlur";
export const REFRACTION_STORAGE_KEY = "cde2.refraction";
export type RefractionMode = "on" | "off";

/**
 * SVG filters inside backdrop-filter render only in Chromium; other engines
 * would drop the whole declaration (losing the blur), so never enable there.
 */
export const refractionSupported = ((): boolean => {
  const brands = (navigator as Navigator & { userAgentData?: { brands?: Array<{ brand: string }> } }).userAgentData?.brands;
  const chromium = brands ? brands.some((entry) => /Chromium|Google Chrome|Microsoft Edge/.test(entry.brand)) : /Chrome\//.test(navigator.userAgent);
  return chromium && typeof CSS !== "undefined" && CSS.supports("backdrop-filter", "blur(1px) url(#cde)");
})();

function storedRefraction(): RefractionMode {
  if (!refractionSupported) return "off";
  return readStorage(REFRACTION_STORAGE_KEY) === "off" ? "off" : "on";
}
export const GLASS_OPACITY_RANGE = { min: 0, max: 100, default: 35 } as const;
export const GLASS_BLUR_RANGE = { min: 0, max: 40, default: 14 } as const;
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

function storedNumber(key: string, range: { min: number; max: number; default: number }): number {
  const raw = readStorage(key);
  const value = raw == null || raw === "" ? Number.NaN : Number(raw);
  return Number.isFinite(value) ? Math.min(range.max, Math.max(range.min, Math.round(value))) : range.default;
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
  /** Panel surface opacity in percent; 0 is fully clear glass. */
  glassOpacity: storedNumber(GLASS_OPACITY_STORAGE_KEY, GLASS_OPACITY_RANGE),
  /** Backdrop blur radius in CSS pixels. */
  glassBlur: storedNumber(GLASS_BLUR_STORAGE_KEY, GLASS_BLUR_RANGE),
  /** Edge refraction on glass panels (Chromium only). */
  refraction: storedRefraction(),
});

export const scenePalette = computed<ScenePalette>(() => SCENE_PALETTES[appearance.theme]);

export function applyAppearance(): void {
  const root = document.documentElement;
  root.dataset.theme = appearance.theme;
  root.dataset.transparency = appearance.transparency;
  root.dataset.refraction = appearance.refraction;
  root.style.setProperty("--glass-alpha", String(appearance.glassOpacity / 100));
  root.style.setProperty("--glass-blur-user", `${appearance.glassBlur}px`);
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

export function setGlassOpacity(percent: number): void {
  if (!Number.isFinite(percent)) return;
  appearance.glassOpacity = Math.min(GLASS_OPACITY_RANGE.max, Math.max(GLASS_OPACITY_RANGE.min, Math.round(percent)));
  writeStorage(GLASS_OPACITY_STORAGE_KEY, String(appearance.glassOpacity));
  applyAppearance();
}

export function setGlassBlur(pixels: number): void {
  if (!Number.isFinite(pixels)) return;
  appearance.glassBlur = Math.min(GLASS_BLUR_RANGE.max, Math.max(GLASS_BLUR_RANGE.min, Math.round(pixels)));
  writeStorage(GLASS_BLUR_STORAGE_KEY, String(appearance.glassBlur));
  applyAppearance();
}

export function setRefraction(mode: RefractionMode): void {
  if (!refractionSupported) return;
  appearance.refraction = mode;
  writeStorage(REFRACTION_STORAGE_KEY, mode);
  applyAppearance();
}

export function resetGlass(): void {
  setGlassOpacity(GLASS_OPACITY_RANGE.default);
  setGlassBlur(GLASS_BLUR_RANGE.default);
  setRefraction("on");
}

function reloadFromStorage(): void {
  appearance.theme = storedTheme();
  appearance.transparency = storedTransparency();
  appearance.glassOpacity = storedNumber(GLASS_OPACITY_STORAGE_KEY, GLASS_OPACITY_RANGE);
  appearance.glassBlur = storedNumber(GLASS_BLUR_STORAGE_KEY, GLASS_BLUR_RANGE);
  appearance.refraction = storedRefraction();
  applyAppearance();
}

const STORAGE_KEYS = new Set([THEME_STORAGE_KEY, TRANSPARENCY_STORAGE_KEY, GLASS_OPACITY_STORAGE_KEY, GLASS_BLUR_STORAGE_KEY, REFRACTION_STORAGE_KEY]);

/** Applies the stored appearance and follows changes made in other same-origin windows. */
export function initializeAppearance(): () => void {
  reloadFromStorage();
  const onStorage = (event: StorageEvent): void => {
    if (event.key === null || STORAGE_KEYS.has(event.key)) reloadFromStorage();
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
