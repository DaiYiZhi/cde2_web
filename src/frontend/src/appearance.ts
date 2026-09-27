import { computed, reactive } from "vue";
import { SCENE_PALETTES, type ScenePalette, type ThemeName } from "./domain/visualTheme";

export type { ThemeName } from "./domain/visualTheme";
export type TransparencyMode = "normal" | "reduced";
export type RefractionMode = "on" | "off";
/** Displacement maps: the three liquid-glass-react lens maps, or a rim-only map sized to each surface. */
export type GlassMode = "standard" | "polar" | "prominent" | "rim";
export const GLASS_MODES: readonly GlassMode[] = ["standard", "polar", "prominent", "rim"];

// The inline boot script in index.html/operator.html reads the theme,
// transparency, opacity and blur keys so the first paint already matches.
export const THEME_STORAGE_KEY = "cde2.theme";
export const TRANSPARENCY_STORAGE_KEY = "cde2.transparency";
export const REFRACTION_STORAGE_KEY = "cde2.refraction";
export const GLASS_MODE_STORAGE_KEY = "cde2.glassMode";
// Color split on large panels multiplies the filter cost (three displacements per panel), so it is opt-in.
export const PANEL_ABERRATION_STORAGE_KEY = "cde2.glassPanelAberration";
/**
 * Where the lens runs: "full" = every glass surface, "chrome" = only small
 * chrome (docks, HUD, menus), "frost" = frost and rims only. "auto" starts at
 * full (frost on a software WebGL renderer) and steps down if scene frames
 * are measurably slow; see liquidGlass.ts.
 */
export const GLASS_QUALITY_STORAGE_KEY = "cde2.glassQuality";
export type GlassQualityLevel = "full" | "chrome" | "frost";
export type GlassQuality = "auto" | GlassQualityLevel;
export const GLASS_QUALITIES: readonly GlassQuality[] = ["auto", "full", "chrome", "frost"];

interface NumberSetting { key: string; min: number; max: number; default: number }
/** Panel tint opacity in percent; 0 is fully clear glass. */
export const GLASS_OPACITY_RANGE = { key: "cde2.glassOpacity", min: 0, max: 100, default: 18 } as const satisfies NumberSetting;
/** Backdrop frost (blur radius) in CSS pixels. */
export const GLASS_BLUR_RANGE = { key: "cde2.glassBlur", min: 0, max: 40, default: 6 } as const satisfies NumberSetting;
/** Displacement strength in CSS pixels (liquid-glass-react `displacementScale`). */
export const GLASS_REFRACTION_RANGE = { key: "cde2.glassRefraction", min: 0, max: 150, default: 70 } as const satisfies NumberSetting;
/** Chromatic aberration (liquid-glass-react `aberrationIntensity`). */
export const GLASS_ABERRATION_RANGE = { key: "cde2.glassAberration", min: 0, max: 10, default: 2 } as const satisfies NumberSetting;
/** Elastic pull toward the pointer in percent (liquid-glass-react `elasticity` × 100). */
export const GLASS_ELASTICITY_RANGE = { key: "cde2.glassElasticity", min: 0, max: 100, default: 15 } as const satisfies NumberSetting;
/** Corner radius of glass surfaces in CSS pixels. */
export const GLASS_RADIUS_RANGE = { key: "cde2.glassRadius", min: 0, max: 32, default: 18 } as const satisfies NumberSetting;
/** Strength of the white edge lines (border, rim, inset highlights) in percent; 100 is the original look. */
export const GLASS_EDGE_RANGE = { key: "cde2.glassEdge", min: 0, max: 100, default: 35 } as const satisfies NumberSetting;
/** Width of the refracting bevel at the rim in CSS pixels (Bevel lens). */
export const GLASS_BEVEL_RANGE = { key: "cde2.glassBevel", min: 4, max: 64, default: 24 } as const satisfies NumberSetting;
/** Bevel curvature in percent: 0 bends gently across the bevel, 100 bends sharply right at the edge. */
export const GLASS_CURVATURE_RANGE = { key: "cde2.glassCurvature", min: 0, max: 100, default: 40 } as const satisfies NumberSetting;
// Kept for existing callers.
export const GLASS_OPACITY_STORAGE_KEY = GLASS_OPACITY_RANGE.key;
export const GLASS_BLUR_STORAGE_KEY = GLASS_BLUR_RANGE.key;
const SYSTEM_REDUCED_QUERY = "(prefers-reduced-transparency: reduce), (prefers-contrast: more)";

/**
 * The SVG displacement filter renders on backdrop content only in Chromium;
 * elsewhere the glass keeps its frost, tint and highlights without bending.
 */
export const refractionSupported = ((): boolean => {
  const brands = (navigator as Navigator & { userAgentData?: { brands?: Array<{ brand: string }> } }).userAgentData?.brands;
  const chromium = brands ? brands.some((entry) => /Chromium|Google Chrome|Microsoft Edge/.test(entry.brand)) : /Chrome\//.test(navigator.userAgent);
  return chromium && typeof CSS !== "undefined" && CSS.supports("backdrop-filter", "blur(1px)");
})();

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

function clampSetting(setting: NumberSetting, value: number): number {
  return Math.min(setting.max, Math.max(setting.min, Math.round(value)));
}

function storedNumber(setting: NumberSetting): number {
  const raw = readStorage(setting.key);
  const value = raw == null || raw === "" ? Number.NaN : Number(raw);
  return Number.isFinite(value) ? clampSetting(setting, value) : setting.default;
}

function storedTheme(): ThemeName {
  return readStorage(THEME_STORAGE_KEY) === "light" ? "light" : "dark";
}

function storedTransparency(): TransparencyMode {
  const value = readStorage(TRANSPARENCY_STORAGE_KEY);
  if (value === "normal" || value === "reduced") return value;
  return window.matchMedia(SYSTEM_REDUCED_QUERY).matches ? "reduced" : "normal";
}

function storedRefraction(): RefractionMode {
  if (!refractionSupported) return "off";
  return readStorage(REFRACTION_STORAGE_KEY) === "off" ? "off" : "on";
}

function storedQuality(): GlassQuality {
  const value = readStorage(GLASS_QUALITY_STORAGE_KEY);
  return (GLASS_QUALITIES as readonly string[]).includes(value ?? "") ? value as GlassQuality : "auto";
}

function storedMode(): GlassMode {
  const value = readStorage(GLASS_MODE_STORAGE_KEY);
  return (GLASS_MODES as readonly string[]).includes(value ?? "") ? value as GlassMode : "rim";
}

export const appearance = reactive({
  theme: storedTheme(),
  transparency: storedTransparency(),
  glassOpacity: storedNumber(GLASS_OPACITY_RANGE),
  glassBlur: storedNumber(GLASS_BLUR_RANGE),
  refraction: storedRefraction(),
  glassRefraction: storedNumber(GLASS_REFRACTION_RANGE),
  glassAberration: storedNumber(GLASS_ABERRATION_RANGE),
  glassMode: storedMode(),
  glassElasticity: storedNumber(GLASS_ELASTICITY_RANGE),
  glassRadius: storedNumber(GLASS_RADIUS_RANGE),
  glassEdge: storedNumber(GLASS_EDGE_RANGE),
  glassBevel: storedNumber(GLASS_BEVEL_RANGE),
  glassCurvature: storedNumber(GLASS_CURVATURE_RANGE),
  /** Chromatic aberration on large panels too, not only on small chrome. */
  panelAberration: readStorage(PANEL_ABERRATION_STORAGE_KEY) === "on",
  glassQuality: storedQuality(),
});

export const scenePalette = computed<ScenePalette>(() => SCENE_PALETTES[appearance.theme]);

export function applyAppearance(): void {
  const root = document.documentElement;
  root.dataset.theme = appearance.theme;
  root.dataset.transparency = appearance.transparency;
  root.dataset.refraction = appearance.refraction;
  root.style.setProperty("--glass-alpha", String(appearance.glassOpacity / 100));
  root.style.setProperty("--glass-blur-user", `${appearance.glassBlur}px`);
  root.style.setProperty("--radius-panel", `${appearance.glassRadius}px`);
  root.style.setProperty("--glass-edge-k", String(appearance.glassEdge / 100));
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

type NumberField = "glassOpacity" | "glassBlur" | "glassRefraction" | "glassAberration" | "glassElasticity" | "glassRadius" | "glassEdge" | "glassBevel" | "glassCurvature";

function setNumber(setting: NumberSetting, field: NumberField, value: number): void {
  if (!Number.isFinite(value)) return;
  appearance[field] = clampSetting(setting, value);
  writeStorage(setting.key, String(appearance[field]));
  applyAppearance();
}

export function setGlassOpacity(percent: number): void {
  setNumber(GLASS_OPACITY_RANGE, "glassOpacity", percent);
}

export function setGlassBlur(pixels: number): void {
  setNumber(GLASS_BLUR_RANGE, "glassBlur", pixels);
}

export function setGlassRefraction(pixels: number): void {
  setNumber(GLASS_REFRACTION_RANGE, "glassRefraction", pixels);
}

export function setGlassAberration(intensity: number): void {
  setNumber(GLASS_ABERRATION_RANGE, "glassAberration", intensity);
}

export function setGlassRadius(pixels: number): void {
  setNumber(GLASS_RADIUS_RANGE, "glassRadius", pixels);
}

export function setGlassEdge(percent: number): void {
  setNumber(GLASS_EDGE_RANGE, "glassEdge", percent);
}

export function setGlassBevel(pixels: number): void {
  setNumber(GLASS_BEVEL_RANGE, "glassBevel", pixels);
}

export function setGlassCurvature(percent: number): void {
  setNumber(GLASS_CURVATURE_RANGE, "glassCurvature", percent);
}

export function setGlassElasticity(percent: number): void {
  setNumber(GLASS_ELASTICITY_RANGE, "glassElasticity", percent);
}

export function setRefraction(mode: RefractionMode): void {
  if (!refractionSupported) return;
  appearance.refraction = mode;
  writeStorage(REFRACTION_STORAGE_KEY, mode);
  applyAppearance();
}

export function setGlassQuality(quality: GlassQuality): void {
  if (!GLASS_QUALITIES.includes(quality)) return;
  appearance.glassQuality = quality;
  writeStorage(GLASS_QUALITY_STORAGE_KEY, quality);
  applyAppearance();
}

export function setPanelAberration(enabled: boolean): void {
  appearance.panelAberration = enabled;
  writeStorage(PANEL_ABERRATION_STORAGE_KEY, enabled ? "on" : "off");
  applyAppearance();
}

export function setGlassMode(mode: GlassMode): void {
  if (!GLASS_MODES.includes(mode)) return;
  appearance.glassMode = mode;
  writeStorage(GLASS_MODE_STORAGE_KEY, mode);
  applyAppearance();
}

export function resetGlass(): void {
  setGlassOpacity(GLASS_OPACITY_RANGE.default);
  setGlassBlur(GLASS_BLUR_RANGE.default);
  setGlassRefraction(GLASS_REFRACTION_RANGE.default);
  setGlassAberration(GLASS_ABERRATION_RANGE.default);
  setGlassElasticity(GLASS_ELASTICITY_RANGE.default);
  setGlassRadius(GLASS_RADIUS_RANGE.default);
  setGlassEdge(GLASS_EDGE_RANGE.default);
  setGlassBevel(GLASS_BEVEL_RANGE.default);
  setGlassCurvature(GLASS_CURVATURE_RANGE.default);
  setGlassMode("rim");
  setPanelAberration(false);
  setGlassQuality("auto");
  setRefraction("on");
}

function reloadFromStorage(): void {
  appearance.theme = storedTheme();
  appearance.transparency = storedTransparency();
  appearance.glassOpacity = storedNumber(GLASS_OPACITY_RANGE);
  appearance.glassBlur = storedNumber(GLASS_BLUR_RANGE);
  appearance.refraction = storedRefraction();
  appearance.glassRefraction = storedNumber(GLASS_REFRACTION_RANGE);
  appearance.glassAberration = storedNumber(GLASS_ABERRATION_RANGE);
  appearance.glassMode = storedMode();
  appearance.panelAberration = readStorage(PANEL_ABERRATION_STORAGE_KEY) === "on";
  appearance.glassQuality = storedQuality();
  appearance.glassElasticity = storedNumber(GLASS_ELASTICITY_RANGE);
  appearance.glassRadius = storedNumber(GLASS_RADIUS_RANGE);
  appearance.glassEdge = storedNumber(GLASS_EDGE_RANGE);
  appearance.glassBevel = storedNumber(GLASS_BEVEL_RANGE);
  appearance.glassCurvature = storedNumber(GLASS_CURVATURE_RANGE);
  applyAppearance();
}

const STORAGE_KEYS = new Set([
  THEME_STORAGE_KEY, TRANSPARENCY_STORAGE_KEY, REFRACTION_STORAGE_KEY, GLASS_MODE_STORAGE_KEY, PANEL_ABERRATION_STORAGE_KEY, GLASS_QUALITY_STORAGE_KEY,
  GLASS_OPACITY_RANGE.key, GLASS_BLUR_RANGE.key, GLASS_REFRACTION_RANGE.key, GLASS_ABERRATION_RANGE.key, GLASS_ELASTICITY_RANGE.key,
  GLASS_RADIUS_RANGE.key, GLASS_EDGE_RANGE.key, GLASS_BEVEL_RANGE.key, GLASS_CURVATURE_RANGE.key,
]);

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
