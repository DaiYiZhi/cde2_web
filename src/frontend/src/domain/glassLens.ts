import { watch, type Directive } from "vue";
import { appearance } from "../appearance";

/**
 * Liquid-glass refraction: a per-element SVG displacement filter that bends
 * the backdrop near the rounded edge, like the thick rim of a glass slab.
 * The element's backdrop-filter references it through --glass-lens.
 * Chromium only; elsewhere the surfaces fall back to plain frosted glass.
 */
export interface GlassLensOptions {
  /** Corner radius of the refracting surface in CSS pixels. */
  radius?: number;
  /** Width of the refracting rim in CSS pixels. */
  bezel?: number;
  /** Maximum displacement in CSS pixels at the very edge. */
  scale?: number;
  /** Apply to the element's first child (e.g. the panel inside a window frame). */
  child?: boolean;
}

interface Lens {
  host: HTMLElement;
  options: Required<Omit<GlassLensOptions, "child">> & { child: boolean };
  filter: SVGFilterElement;
  image: SVGFEImageElement;
  displacement: SVGFEDisplacementMapElement;
  observer: ResizeObserver;
  timer: number | null;
  width: number;
  height: number;
  mapKey: string;
}

const SVG_NS = "http://www.w3.org/2000/svg";
// The map is smooth, so half resolution is indistinguishable and 4x cheaper.
const MAP_RESOLUTION = 0.5;
const REGENERATE_DELAY_MS = 120;
const lenses = new Set<Lens>();
let defs: SVGDefsElement | null = null;
let nextId = 0;

function lensEnabled(): boolean {
  return appearance.refraction === "on" && appearance.transparency !== "reduced";
}

function ensureDefs(): SVGDefsElement {
  if (defs?.isConnected) return defs;
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("width", "0");
  svg.setAttribute("height", "0");
  Object.assign(svg.style, { position: "absolute", width: "0", height: "0", overflow: "hidden", pointerEvents: "none" });
  defs = document.createElementNS(SVG_NS, "defs");
  svg.append(defs);
  document.body.append(svg);
  return defs;
}

/** Encodes, per pixel, the direction toward the surface center scaled by a rim-only falloff. */
function lensMap(width: number, height: number, radius: number, bezel: number): string {
  const w = Math.max(2, Math.round(width * MAP_RESOLUTION));
  const h = Math.max(2, Math.round(height * MAP_RESOLUTION));
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const context = canvas.getContext("2d");
  if (!context) return "";
  const image = context.createImageData(w, h);
  const data = image.data;
  const halfX = width / 2;
  const halfY = height / 2;
  const r = Math.max(0, Math.min(radius, halfX, halfY));
  for (let j = 0; j < h; j += 1) {
    const py = (j + 0.5) / MAP_RESOLUTION - halfY;
    for (let i = 0; i < w; i += 1) {
      const px = (i + 0.5) / MAP_RESOLUTION - halfX;
      // Rounded-rectangle distance to the edge and its outward normal.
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
      // Convex-rim profile: strong right at the edge, easing smoothly to flat glass.
      const strength = edge >= 0 ? Math.pow(1 - t, 1.6) : 0;
      // Sample inward: the rim shows content from nearer the center, squeezed like a convex edge.
      const offset = (j * w + i) * 4;
      data[offset] = Math.round(128 - nx * strength * 127);
      data[offset + 1] = Math.round(128 - ny * strength * 127);
      data[offset + 2] = 128;
      data[offset + 3] = 255;
    }
  }
  context.putImageData(image, 0, 0);
  return canvas.toDataURL("image/png");
}

function target(lens: Lens): HTMLElement | null {
  return lens.options.child ? (lens.host.firstElementChild as HTMLElement | null) : lens.host;
}

function sizeFilter(lens: Lens): void {
  for (const element of [lens.filter, lens.image]) {
    element.setAttribute("width", String(lens.width));
    element.setAttribute("height", String(lens.height));
  }
}

function regenerate(lens: Lens): void {
  lens.timer = null;
  if (!lensEnabled() || lens.width < 4 || lens.height < 4) return;
  const key = [lens.width, lens.height, lens.options.radius, lens.options.bezel].join(":");
  if (key === lens.mapKey) return;
  lens.mapKey = key;
  lens.image.setAttribute("href", lensMap(lens.width, lens.height, lens.options.radius, lens.options.bezel));
}

function schedule(lens: Lens): void {
  if (lens.timer != null) window.clearTimeout(lens.timer);
  lens.timer = window.setTimeout(() => regenerate(lens), REGENERATE_DELAY_MS);
}

function applyState(lens: Lens): void {
  const element = target(lens);
  if (!element) return;
  if (lensEnabled()) {
    element.style.setProperty("--glass-lens", `url(#${lens.filter.id})`);
    // A map stretched from the previous size is fine during a resize; refine it once settled.
    if (!lens.mapKey) regenerate(lens);
    else schedule(lens);
  } else {
    element.style.removeProperty("--glass-lens");
  }
}

function attach(host: HTMLElement, options: GlassLensOptions = {}): Lens {
  const id = `cde-glass-lens-${(nextId += 1)}`;
  const filter = document.createElementNS(SVG_NS, "filter");
  filter.id = id;
  filter.setAttribute("filterUnits", "userSpaceOnUse");
  filter.setAttribute("primitiveUnits", "userSpaceOnUse");
  filter.setAttribute("x", "0");
  filter.setAttribute("y", "0");
  filter.setAttribute("color-interpolation-filters", "sRGB");
  const image = document.createElementNS(SVG_NS, "feImage");
  image.setAttribute("x", "0");
  image.setAttribute("y", "0");
  image.setAttribute("preserveAspectRatio", "none");
  image.setAttribute("result", "lens");
  const displacement = document.createElementNS(SVG_NS, "feDisplacementMap");
  displacement.setAttribute("in", "SourceGraphic");
  displacement.setAttribute("in2", "lens");
  displacement.setAttribute("xChannelSelector", "R");
  displacement.setAttribute("yChannelSelector", "G");
  filter.append(image, displacement);
  ensureDefs().append(filter);
  const lens: Lens = {
    host,
    options: { radius: options.radius ?? 18, bezel: options.bezel ?? 34, scale: options.scale ?? 90, child: options.child ?? false },
    filter,
    image,
    displacement,
    observer: new ResizeObserver(() => {
      const element = target(lens);
      if (!element) return;
      lens.width = Math.round(element.offsetWidth);
      lens.height = Math.round(element.offsetHeight);
      sizeFilter(lens);
      if (lensEnabled()) schedule(lens);
    }),
    timer: null,
    width: 0,
    height: 0,
    mapKey: "",
  };
  displacement.setAttribute("scale", String(lens.options.scale));
  const element = target(lens);
  if (element) {
    lens.width = Math.round(element.offsetWidth);
    lens.height = Math.round(element.offsetHeight);
    sizeFilter(lens);
    lens.observer.observe(element);
  }
  lenses.add(lens);
  applyState(lens);
  return lens;
}

function detach(lens: Lens): void {
  if (lens.timer != null) window.clearTimeout(lens.timer);
  lens.observer.disconnect();
  target(lens)?.style.removeProperty("--glass-lens");
  lens.filter.remove();
  lenses.delete(lens);
}

watch(() => [appearance.refraction, appearance.transparency], () => {
  for (const lens of lenses) applyState(lens);
});

const HOST_KEY = Symbol("glassLens");
type LensHost = HTMLElement & { [HOST_KEY]?: Lens };

export const vGlassLens: Directive<HTMLElement, GlassLensOptions | undefined> = {
  mounted(element, binding) {
    (element as LensHost)[HOST_KEY] = attach(element, binding.value);
  },
  unmounted(element) {
    const lens = (element as LensHost)[HOST_KEY];
    if (lens) detach(lens);
    delete (element as LensHost)[HOST_KEY];
  },
};
