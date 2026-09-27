import { reactive, watch, type Directive } from "vue";
import { appearance, refractionSupported, type GlassQualityLevel } from "../appearance";
import { LENS_DISPLACEMENT_MAPS } from "./liquidGlassMaps";

/**
 * Liquid glass for Vue, ported from liquid-glass-react (MIT, Max Rovensky;
 * license text in liquidGlassMaps.ts). Each glass surface gets:
 *
 * - the liquid-glass-react SVG filter (lens-map displacement, split per color
 *   channel for chromatic aberration) appended to its own backdrop-filter, so
 *   the frosted scene behind it bends while its content stays sharp;
 * - a masked rim whose highlight angle and strength follow the pointer (the
 *   reference's screen + overlay pair, merged into one normal-blend layer);
 * - an inset edge-light layer and, for small interactive chrome, a hover sheen;
 * - optional elastic pull toward the pointer.
 *
 * Differences from the React original: the reference draws the backdrop on a
 * child "warp" layer, but Chromium treats an ancestor with rounded overflow
 * clipping as a backdrop root, so a child of a clipped panel would see nothing;
 * the filter therefore runs in the surface's own backdrop-filter. A
 * backdrop-filter cannot sample outside its surface, so lens maps displace
 * inward (magnifying) instead of outward. Layers are injected as the surface's
 * first children and shifted back by its scroll offset, so scrolling surfaces
 * stay covered. Refraction cost is managed by glass quality levels below.
 */

export interface LiquidGlassOptions {
  /** Style the first element child (a panel inside a tile or window frame). */
  child?: boolean;
  /** Multiplier for the global elasticity; 0 keeps the surface still. */
  elastic?: number;
  /** Adds hover and press sheen for small clickable chrome. */
  interactive?: boolean;
  /** Small chrome (docks, HUD, popovers, menus) keeps the color split even when panels skip it. */
  chrome?: boolean;
  /** Multiplier for refraction strength, e.g. for very wide, short surfaces. */
  refraction?: number;
}

interface Glass {
  host: HTMLElement;
  target: HTMLElement;
  options: Required<LiquidGlassOptions>;
  layers: HTMLElement[];
  filter: SVGFilterElement;
  observer: ResizeObserver;
  width: number;
  height: number;
  mapTimer: number | null;
  translate: { x: number; y: number };
  rimKey: number;
  onScroll: () => void;
  addedPosition: boolean;
}

const SVG_NS = "http://www.w3.org/2000/svg";
// Elastic pull starts this far from a surface's edge (liquid-glass-react activation zone).
const ACTIVATION_ZONE_PX = 200;
// Rims track the pointer only within this distance of a surface.
const RIM_TRACKING_PX = 160;
// Rim maps are smooth, so half resolution is indistinguishable and 4x cheaper.
const RIM_MAP_RESOLUTION = 0.5;
const RIM_MAP_DELAY_MS = 120;
const glasses = new Set<Glass>();
const rimMaps = new Map<string, string>();
let defs: SVGDefsElement | null = null;
let nextId = 0;
let pointer: { x: number; y: number } | null = null;
let pointerFrame = 0;
const reducedMotion = typeof window !== "undefined" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

function refractionActive(): boolean {
  return refractionSupported && appearance.refraction === "on" && appearance.transparency !== "reduced" && appearance.glassRefraction > 0;
}

/**
 * The lens is re-filtered on every scene frame for every surface it covers,
 * which a GPU absorbs but a software rasterizer (VMs, remote desktops, missing
 * drivers, headless browsers) cannot. With quality "auto" the level starts at
 * "full" ("frost" on a software WebGL renderer) and steps down one level each
 * time a window of scene frames is measurably slow. It never steps back up by
 * itself; choosing a level in Glass settings overrides it.
 */
export const glassQualityState = reactive({
  autoLevel: "full" as GlassQualityLevel,
  softwareRenderer: false,
  /** Median scene frame time that caused the last automatic step down. */
  lastSlowFrameMs: 0,
});

function qualityLevel(): GlassQualityLevel {
  return appearance.glassQuality === "auto" ? glassQualityState.autoLevel : appearance.glassQuality;
}

function lensFor(glass: Glass): boolean {
  if (!refractionActive()) return false;
  const level = qualityLevel();
  return level === "full" || (level === "chrome" && glass.options.chrome);
}

// Frame governor: sample intervals between consecutive scene renders.
const SLOW_FRAME_MS = 28;
const GOVERNOR_SAMPLES = 24;
let lastRenderAt = 0;
let samples: number[] = [];

function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.floor(sorted.length / 2)] ?? 0;
}

function publishQuality(): void {
  document.documentElement.dataset.glassQuality = qualityLevel();
  for (const glass of glasses) applyRefraction(glass);
}

function setAutoLevel(level: GlassQualityLevel): void {
  glassQualityState.autoLevel = level;
  // Frames from the previous level say nothing about the new one.
  samples = [];
  publishQuality();
}

function resetAutoLevel(): void {
  glassQualityState.lastSlowFrameMs = 0;
  setAutoLevel(glassQualityState.softwareRenderer ? "frost" : "full");
}

/** Called by the orbit view after each WebGL render. */
export function noteSceneFrame(now = performance.now()): void {
  const interval = now - lastRenderAt;
  lastRenderAt = now;
  if (appearance.glassQuality !== "auto" || glassQualityState.autoLevel === "frost" || !refractionActive()) return;
  // Gaps between separate interactions are idle time, not frame cost.
  if (interval < 4 || interval > 750) return;
  samples.push(interval);
  if (samples.length < GOVERNOR_SAMPLES) return;
  const typical = median(samples);
  samples = [];
  if (typical <= SLOW_FRAME_MS) return;
  glassQualityState.lastSlowFrameMs = typical;
  const next = glassQualityState.autoLevel === "full" ? "chrome" : "frost";
  console.info(`[cde2] Glass quality lowered to "${next}": scene frames took ${Math.round(typical)} ms. Glass settings → Quality overrides this.`);
  setAutoLevel(next);
}

/** The orbit view reports whether WebGL runs on a software rasterizer. */
export function setSoftwareRenderer(software: boolean): void {
  if (glassQualityState.softwareRenderer === software) return;
  glassQualityState.softwareRenderer = software;
  if (appearance.glassQuality === "auto") resetAutoLevel();
}

if (typeof document !== "undefined") document.documentElement.dataset.glassQuality = qualityLevel();

function svg<K extends keyof SVGElementTagNameMap>(tag: K, attributes: Record<string, string | number>): SVGElementTagNameMap[K] {
  const element = document.createElementNS(SVG_NS, tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, String(value));
  return element;
}

function ensureDefs(): SVGDefsElement {
  if (defs?.isConnected) return defs;
  const root = svg("svg", { "aria-hidden": "true", width: 0, height: 0, focusable: "false" });
  Object.assign(root.style, { position: "absolute", width: "0", height: "0", overflow: "hidden", pointerEvents: "none" });
  defs = svg("defs", {});
  root.append(defs);
  document.body.append(root);
  return defs;
}

/**
 * A rim-only map for large rectangles: the backdrop is pulled inward near the
 * rounded edge, like the thick rim of a glass slab, and left flat elsewhere.
 * X is encoded in red, Y in green and blue (the filter reads R and B).
 */
/** Bevel width, capped so opposite bevels never overlap on small surfaces. */
function rimBezel(width: number, height: number): number {
  return Math.max(4, Math.min(appearance.glassBevel, Math.min(width, height) * 0.4));
}

/** Profile exponent: curvature 0 bends gently across the whole bevel, 100 bends sharply at the edge. */
function rimExponent(): number {
  return 1 + (appearance.glassCurvature / 100) * 3;
}

function rimMap(width: number, height: number, radius: number): string {
  const exponent = rimExponent();
  const key = `${width}x${height}r${radius}b${rimBezel(width, height)}e${exponent}`;
  const cached = rimMaps.get(key);
  if (cached) return cached;
  const w = Math.max(2, Math.round(width * RIM_MAP_RESOLUTION));
  const h = Math.max(2, Math.round(height * RIM_MAP_RESOLUTION));
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const context = canvas.getContext("2d");
  if (!context) return "";
  const image = context.createImageData(w, h);
  const halfX = width / 2;
  const halfY = height / 2;
  const r = Math.max(0, Math.min(radius, halfX, halfY));
  const bezel = rimBezel(width, height);
  for (let j = 0; j < h; j += 1) {
    const py = (j + 0.5) / RIM_MAP_RESOLUTION - halfY;
    for (let i = 0; i < w; i += 1) {
      const px = (i + 0.5) / RIM_MAP_RESOLUTION - halfX;
      const qx = Math.abs(px) - (halfX - r);
      const qy = Math.abs(py) - (halfY - r);
      let nx = 0;
      let ny = 0;
      let edge: number;
      if (qx > 0 && qy > 0) {
        const length = Math.hypot(qx, qy) || 1;
        edge = r - length;
        nx = (qx / length) * Math.sign(px);
        ny = (qy / length) * Math.sign(py);
      } else if (qx > qy) {
        edge = r - qx;
        nx = Math.sign(px);
      } else {
        edge = r - qy;
        ny = Math.sign(py);
      }
      const t = Math.min(1, Math.max(0, edge / bezel));
      const strength = edge >= 0 ? (1 - t) ** exponent : 0;
      const offset = (j * w + i) * 4;
      image.data[offset] = Math.round(128 - nx * strength * 127);
      image.data[offset + 1] = Math.round(128 - ny * strength * 127);
      image.data[offset + 2] = image.data[offset + 1]!;
      image.data[offset + 3] = 255;
    }
  }
  context.putImageData(image, 0, 0);
  const url = canvas.toDataURL("image/png");
  if (rimMaps.size > 64) rimMaps.clear();
  rimMaps.set(key, url);
  return url;
}

function cornerRadius(glass: Glass): number {
  return Number.parseFloat(getComputedStyle(glass.target).borderTopLeftRadius) || 0;
}

/** The liquid-glass-react filter graph: per-channel displacement recombined with screen blending. */
function buildFilter(glass: Glass): void {
  const { filter, width, height } = glass;
  filter.replaceChildren();
  for (const [name, value] of Object.entries({ x: 0, y: 0, width, height })) filter.setAttribute(name, String(value));
  if (!lensFor(glass) || width < 4 || height < 4) return;
  const mode = appearance.glassMode;
  const href = mode === "rim" ? rimMap(width, height, cornerRadius(glass)) : LENS_DISPLACEMENT_MAPS[mode];
  // The reference samples lens maps outward (-1) because its warp layer's filter
  // region extends past the glass. A backdrop-filter cannot read beyond the
  // surface, so outward samples would be transparent smears at the rim; sample
  // inward (positive scale) instead, which magnifies like a convex lens.
  // The prominent map encodes Y in green (its blue channel is ~0 everywhere).
  const yChannel = mode === "prominent" ? "G" : "B";
  // Over light backgrounds the reference halves displacement so bright edges don't smear.
  let scale = appearance.glassRefraction * glass.options.refraction * (appearance.theme === "light" ? 0.5 : 1);
  // The profile slope at the edge is the exponent; keep the mapping monotonic so the rim never folds over.
  if (mode === "rim") scale = Math.min(scale, rimBezel(width, height) * 2 / rimExponent() * 0.9);
  // Three displacements cost about twice one; large panels split color only on request.
  const aberration = glass.options.chrome || appearance.panelAberration ? appearance.glassAberration : 0;
  filter.append(svg("feImage", {
    x: 0, y: 0, width, height, href, result: "map",
    preserveAspectRatio: mode === "rim" ? "none" : "xMidYMid slice",
  }));
  const displace = (factor: number, result: string): SVGFEDisplacementMapElement => svg("feDisplacementMap", {
    in: "SourceGraphic", in2: "map", scale: scale * factor, xChannelSelector: "R", yChannelSelector: yChannel, result,
  });
  if (aberration <= 0) {
    filter.append(displace(1, "displaced"));
    return;
  }
  const isolate = (input: string, row: number, result: string): SVGFEColorMatrixElement => {
    const values = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0];
    values[row * 6] = 1;
    return svg("feColorMatrix", { in: input, type: "matrix", values: values.join(" "), result });
  };
  filter.append(
    displace(1, "red"), isolate("red", 0, "redChannel"),
    displace(1 - aberration * 0.05, "green"), isolate("green", 1, "greenChannel"),
    displace(1 - aberration * 0.1, "blue"), isolate("blue", 2, "blueChannel"),
    svg("feBlend", { in: "greenChannel", in2: "blueChannel", mode: "screen", result: "greenBlue" }),
    svg("feBlend", { in: "redChannel", in2: "greenBlue", mode: "screen", result: "rgb" }),
    svg("feGaussianBlur", { in: "rgb", stdDeviation: Math.max(0.1, 0.5 - aberration * 0.1) }),
  );
}

function applyRefraction(glass: Glass): void {
  const style = glass.target.style;
  if (lensFor(glass)) {
    // --lg-backdrop is the surface's frost (theme.css); the lens runs on the frosted backdrop.
    const value = `var(--lg-backdrop) url(#${glass.filter.id})`;
    style.setProperty("-webkit-backdrop-filter", value);
    style.setProperty("backdrop-filter", value);
  } else {
    style.removeProperty("-webkit-backdrop-filter");
    style.removeProperty("backdrop-filter");
  }
  buildFilter(glass);
}

function measure(glass: Glass): void {
  const width = Math.round(glass.target.offsetWidth);
  const height = Math.round(glass.target.offsetHeight);
  if (width === glass.width && height === glass.height) return;
  const first = glass.width === 0;
  glass.width = width;
  glass.height = height;
  if (appearance.glassMode !== "rim" || first) {
    buildFilter(glass);
    return;
  }
  // A stretched rim map is fine mid-resize; regenerate once the size settles.
  const image = glass.filter.querySelector("feImage");
  image?.setAttribute("width", String(width));
  image?.setAttribute("height", String(height));
  for (const [name, value] of Object.entries({ width, height })) glass.filter.setAttribute(name, String(value));
  if (glass.mapTimer != null) window.clearTimeout(glass.mapTimer);
  glass.mapTimer = window.setTimeout(() => {
    glass.mapTimer = null;
    buildFilter(glass);
  }, RIM_MAP_DELAY_MS);
}

function layer(className: string): HTMLElement {
  const element = document.createElement("span");
  element.className = `lg-layer ${className}`;
  element.setAttribute("aria-hidden", "true");
  return element;
}

/** Rim highlight angle and strength follow the pointer (liquid-glass-react border layers). */
function updateRim(glass: Glass, rect: DOMRect): void {
  if (!pointer || rect.width <= 0 || rect.height <= 0) return;
  // Only surfaces near the pointer track it; each rim restyle repaints blended layers.
  const edgeX = Math.max(0, rect.left - pointer.x, pointer.x - rect.right);
  const edgeY = Math.max(0, rect.top - pointer.y, pointer.y - rect.bottom);
  if (Math.hypot(edgeX, edgeY) > RIM_TRACKING_PX) return;
  const clamp = (value: number): number => Math.max(-60, Math.min(60, value));
  // Whole-percent steps: finer changes are invisible and would restyle every pixel of motion.
  const x = Math.round(clamp(((pointer.x - (rect.left + rect.width / 2)) / rect.width) * 100));
  const y = Math.round(clamp(((pointer.y - (rect.top + rect.height / 2)) / rect.height) * 100));
  if (glass.rimKey === x * 1000 + y) return;
  glass.rimKey = x * 1000 + y;
  const style = glass.target.style;
  style.setProperty("--lg-angle", `${(135 + x * 1.2).toFixed(1)}deg`);
  style.setProperty("--lg-s1", `${Math.max(10, 33 + y * 0.3).toFixed(1)}%`);
  style.setProperty("--lg-s2", `${Math.min(90, 66 + y * 0.4).toFixed(1)}%`);
  style.setProperty("--lg-oa1", (0.32 + Math.abs(x) * 0.008).toFixed(3));
  style.setProperty("--lg-oa2", (0.6 + Math.abs(x) * 0.012).toFixed(3));
}

/** Directional stretch and pull toward a nearby pointer (liquid-glass-react elasticity). */
function updateElastic(glass: Glass, rect: DOMRect): void {
  const elasticity = (appearance.glassElasticity / 100) * glass.options.elastic;
  const host = glass.host;
  if (!pointer || elasticity <= 0 || reducedMotion) {
    if (glass.translate.x || glass.translate.y || host.style.transform) {
      glass.translate = { x: 0, y: 0 };
      host.style.removeProperty("transform");
    }
    return;
  }
  // Measure from the untransformed position so the pull cannot feed back on itself.
  const centerX = rect.left + rect.width / 2 - glass.translate.x;
  const centerY = rect.top + rect.height / 2 - glass.translate.y;
  const dx = pointer.x - centerX;
  const dy = pointer.y - centerY;
  const edgeX = Math.max(0, Math.abs(dx) - host.offsetWidth / 2);
  const edgeY = Math.max(0, Math.abs(dy) - host.offsetHeight / 2);
  const edge = Math.hypot(edgeX, edgeY);
  const distance = Math.hypot(dx, dy);
  if (edge > ACTIVATION_ZONE_PX || distance === 0) {
    glass.translate = { x: 0, y: 0 };
    host.style.removeProperty("transform");
    return;
  }
  const fade = 1 - edge / ACTIVATION_ZONE_PX;
  const nx = Math.abs(dx / distance);
  const ny = Math.abs(dy / distance);
  const stretch = Math.min(distance / 300, 1) * elasticity * fade;
  const scaleX = Math.max(0.8, 1 + nx * stretch * 0.3 - ny * stretch * 0.15);
  const scaleY = Math.max(0.8, 1 + ny * stretch * 0.3 - nx * stretch * 0.15);
  glass.translate = { x: dx * elasticity * 0.1 * fade, y: dy * elasticity * 0.1 * fade };
  host.style.transform = `translate(${glass.translate.x.toFixed(2)}px, ${glass.translate.y.toFixed(2)}px) scale(${scaleX.toFixed(4)}, ${scaleY.toFixed(4)})`;
}

function onPointerFrame(): void {
  pointerFrame = 0;
  // Read every rectangle before writing any style to avoid layout thrashing.
  const rects = [...glasses].map((glass) => [glass, glass.host.getBoundingClientRect(), glass.target.getBoundingClientRect()] as const);
  for (const [glass, hostRect, targetRect] of rects) {
    updateRim(glass, targetRect);
    if (glass.options.elastic > 0) updateElastic(glass, hostRect);
  }
}

function onPointerMove(event: PointerEvent): void {
  // While a button is held the pointer is dragging the camera, a handle or a
  // window; restyling glass then only costs frames. Resume on release.
  if (event.buttons) return;
  pointer = { x: event.clientX, y: event.clientY };
  if (!pointerFrame) pointerFrame = window.requestAnimationFrame(onPointerFrame);
}

function onPointerLeave(): void {
  pointer = null;
  for (const glass of glasses) {
    glass.translate = { x: 0, y: 0 };
    if (glass.options.elastic > 0) glass.host.style.removeProperty("transform");
  }
}

function listen(active: boolean): void {
  if (active) {
    window.addEventListener("pointermove", onPointerMove, { passive: true });
    document.documentElement.addEventListener("pointerleave", onPointerLeave);
    window.addEventListener("blur", onPointerLeave);
  } else {
    window.removeEventListener("pointermove", onPointerMove);
    document.documentElement.removeEventListener("pointerleave", onPointerLeave);
    window.removeEventListener("blur", onPointerLeave);
    if (pointerFrame) window.cancelAnimationFrame(pointerFrame);
    pointerFrame = 0;
  }
}

function attach(host: HTMLElement, value: LiquidGlassOptions = {}): Glass | null {
  const target = value.child ? host.firstElementChild as HTMLElement | null : host;
  if (!target) return null;
  const options: Required<LiquidGlassOptions> = {
    child: value.child ?? false, chrome: value.chrome ?? false, elastic: value.elastic ?? 0, interactive: value.interactive ?? false, refraction: value.refraction ?? 1,
  };
  const filter = svg("filter", {
    id: `cde-liquid-glass-${(nextId += 1)}`,
    filterUnits: "userSpaceOnUse", primitiveUnits: "userSpaceOnUse", "color-interpolation-filters": "sRGB",
  });
  ensureDefs().append(filter);
  const layers = [layer("lg-edge"), layer("lg-rim")];
  if (options.interactive) layers.push(layer("lg-hover"));
  target.prepend(...layers);
  target.classList.add("lg-host");
  if (options.interactive) target.classList.add("lg-interactive");
  if (options.elastic > 0) host.classList.add("lg-elastic");
  const addedPosition = getComputedStyle(target).position === "static";
  if (addedPosition) target.style.position = "relative";
  const glass: Glass = {
    host, target, options, layers, filter,
    observer: new ResizeObserver(() => measure(glass)),
    width: 0, height: 0, mapTimer: null, translate: { x: 0, y: 0 }, rimKey: Number.NaN,
    // Layers are positioned in the scrolling box; shift them back by the scroll offset.
    onScroll: () => {
      target.style.setProperty("--lg-sx", `${target.scrollLeft}px`);
      target.style.setProperty("--lg-sy", `${target.scrollTop}px`);
    },
    addedPosition,
  };
  target.addEventListener("scroll", glass.onScroll, { passive: true });
  glass.observer.observe(target);
  if (!glasses.size) listen(true);
  glasses.add(glass);
  measure(glass);
  applyRefraction(glass);
  return glass;
}

function detach(glass: Glass): void {
  if (glass.mapTimer != null) window.clearTimeout(glass.mapTimer);
  glass.observer.disconnect();
  glass.target.removeEventListener("scroll", glass.onScroll);
  for (const element of glass.layers) element.remove();
  glass.target.classList.remove("lg-host", "lg-interactive");
  glass.host.classList.remove("lg-elastic");
  glass.host.style.removeProperty("transform");
  glass.target.style.removeProperty("-webkit-backdrop-filter");
  glass.target.style.removeProperty("backdrop-filter");
  if (glass.addedPosition) glass.target.style.removeProperty("position");
  glass.filter.remove();
  glasses.delete(glass);
  if (!glasses.size) listen(false);
}

watch(
  () => [appearance.refraction, appearance.transparency, appearance.theme, appearance.glassMode, appearance.glassRefraction, appearance.glassAberration, appearance.panelAberration, appearance.glassBevel, appearance.glassCurvature],
  () => { for (const glass of glasses) applyRefraction(glass); },
);
// The rim map follows each surface's corner radius; rebuild once the new radius has been styled.
watch(() => appearance.glassRadius, () => {
  window.requestAnimationFrame(() => { for (const glass of glasses) buildFilter(glass); });
});
watch(() => appearance.glassElasticity, () => {
  if (pointer && !pointerFrame) pointerFrame = window.requestAnimationFrame(onPointerFrame);
});
// Choosing "auto" again starts a fresh measurement from the baseline level.
watch(() => appearance.glassQuality, (quality) => {
  if (quality === "auto") resetAutoLevel();
  else {
    samples = [];
    publishQuality();
  }
});

const HOST_KEY = Symbol("liquidGlass");
type GlassHost = HTMLElement & { [HOST_KEY]?: Glass | null };

export const vLiquidGlass: Directive<HTMLElement, LiquidGlassOptions | undefined> = {
  mounted(element, binding) {
    (element as GlassHost)[HOST_KEY] = attach(element, binding.value);
  },
  unmounted(element) {
    const glass = (element as GlassHost)[HOST_KEY];
    if (glass) detach(glass);
    delete (element as GlassHost)[HOST_KEY];
  },
};
