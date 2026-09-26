import type { PanelLayoutNode } from "../types/dashboard";

export type LayoutMode = "tiles" | "windows";
export type WindowEdge = "n" | "s" | "e" | "w" | "ne" | "nw" | "se" | "sw";

/**
 * A floating window in workspace pixels. The stored rectangle is the grid
 * "cell" the window occupies; windows render inset by WINDOW_GAP / 2 so that
 * windows snapped to adjacent grid lines keep a gutter between them.
 */
export interface WindowRect {
  id: string;
  x: number;
  y: number;
  w: number;
  h: number;
  maximized?: boolean;
}

export interface WorkspaceSize {
  width: number;
  height: number;
}

export const WINDOW_GAP = 8;
/** A maximized window leaves the scene's floating view dock uncovered, like a desktop taskbar. */
export const MAXIMIZED_TOP = 56;
export const WINDOW_MIN_WIDTH = 220;
export const WINDOW_MIN_HEIGHT = 140;
export const SNAP_SIZES = [0, 8, 16, 24, 32, 48] as const;
export const DEFAULT_SNAP_SIZE = 24;
export const WINDOW_EDGES: readonly WindowEdge[] = ["n", "s", "e", "w", "ne", "nw", "se", "sw"];
// Part of a window that must stay inside the workspace so it can be grabbed again.
const REACHABLE_WIDTH = 96;
const REACHABLE_HEIGHT = 40;
const TILE_COLUMNS = 12;
const TILE_ROWS = 18;

function finite(value: unknown, fallback: number): number {
  const number = Number(value);
  return Number.isFinite(number) ? number : fallback;
}

function clampValue(value: number, minimum: number, maximum: number): number {
  return Math.min(Math.max(value, minimum), Math.max(minimum, maximum));
}

export function isLayoutMode(value: unknown): value is LayoutMode {
  return value === "tiles" || value === "windows";
}

export function normalizeSnapSize(value: unknown): number {
  const number = Math.round(finite(value, DEFAULT_SNAP_SIZE));
  return (SNAP_SIZES as readonly number[]).includes(number) ? number : DEFAULT_SNAP_SIZE;
}

export function snapValue(value: number, step: number): number {
  return step > 0 ? Math.round(value / step) * step : Math.round(value);
}

/** The rectangle actually shown: large enough, and never dragged out of reach. */
export function effectiveRect(rect: WindowRect, size: WorkspaceSize): WindowRect {
  if (rect.maximized) {
    const top = Math.min(MAXIMIZED_TOP, Math.max(0, size.height - WINDOW_MIN_HEIGHT));
    return { ...rect, x: 0, y: top, w: size.width, h: size.height - top };
  }
  const w = clampValue(rect.w, WINDOW_MIN_WIDTH, size.width);
  const h = clampValue(rect.h, WINDOW_MIN_HEIGHT, size.height);
  return {
    ...rect,
    w,
    h,
    x: clampValue(rect.x, REACHABLE_WIDTH - w, size.width - REACHABLE_WIDTH),
    y: clampValue(rect.y, 0, size.height - REACHABLE_HEIGHT),
  };
}

/** Snaps a moved window's origin to the grid, keeping its size and staying reachable. */
export function snapMove(rect: WindowRect, step: number, size: WorkspaceSize): WindowRect {
  const reachable = effectiveRect(rect, size);
  const floorToGrid = (value: number): number => (step > 0 ? Math.floor(value / step) * step : value);
  const ceilToGrid = (value: number): number => (step > 0 ? Math.ceil(value / step) * step : value);
  // Grid-aligned bounds, so the clamp that keeps a window grabbable never pushes it off the grid.
  const minX = ceilToGrid(REACHABLE_WIDTH - reachable.w);
  const maxX = floorToGrid(size.width - REACHABLE_WIDTH);
  const maxY = floorToGrid(size.height - REACHABLE_HEIGHT);
  return {
    ...reachable,
    x: clampValue(snapValue(reachable.x, step), minX, maxX),
    y: clampValue(snapValue(reachable.y, step), 0, maxY),
  };
}

/** Applies a resize drag to the given edges; the minimum size is rounded up to whole grid cells. */
export function resizeRect(start: WindowRect, edge: WindowEdge, dx: number, dy: number, step: number): WindowRect {
  const minWidth = step > 0 ? Math.ceil(WINDOW_MIN_WIDTH / step) * step : WINDOW_MIN_WIDTH;
  const minHeight = step > 0 ? Math.ceil(WINDOW_MIN_HEIGHT / step) * step : WINDOW_MIN_HEIGHT;
  let left = start.x;
  let top = start.y;
  let right = start.x + start.w;
  let bottom = start.y + start.h;
  if (edge.includes("w")) left = Math.min(snapValue(left + dx, step), right - minWidth);
  if (edge.includes("e")) right = Math.max(snapValue(right + dx, step), left + minWidth);
  if (edge.includes("n")) top = Math.min(snapValue(top + dy, step), bottom - minHeight);
  if (edge.includes("s")) bottom = Math.max(snapValue(bottom + dy, step), top + minHeight);
  return { ...start, x: left, y: top, w: right - left, h: bottom - top };
}

/** Converts the tile layout to windows at the same place, so switching modes keeps the arrangement. */
export function windowsFromTiles(tiles: readonly PanelLayoutNode[], size: WorkspaceSize, step: number): WindowRect[] {
  const cellWidth = size.width / TILE_COLUMNS;
  const cellHeight = Math.max(36, size.height / TILE_ROWS);
  return tiles.map((tile) => {
    const x = snapValue(tile.x * cellWidth, step);
    const y = snapValue(tile.y * cellHeight, step);
    const right = snapValue((tile.x + tile.w) * cellWidth, step);
    const bottom = snapValue((tile.y + tile.h) * cellHeight, step);
    return { id: tile.id, x, y, w: Math.max(WINDOW_MIN_WIDTH, right - x), h: Math.max(WINDOW_MIN_HEIGHT, bottom - y) };
  });
}

/**
 * Validates stored windows against the known panel ids, keeping their
 * stacking order. Panels missing from storage are cascaded on top.
 * Returns null when nothing usable was stored.
 */
export function normalizeWindowLayout(value: unknown, ids: readonly string[]): WindowRect[] | null {
  if (!Array.isArray(value)) return null;
  const known = new Set(ids);
  const seen = new Set<string>();
  const rects: WindowRect[] = [];
  for (const entry of value) {
    if (!entry || typeof entry !== "object") continue;
    const record = entry as Record<string, unknown>;
    const id = String(record.id);
    if (!known.has(id) || seen.has(id)) continue;
    seen.add(id);
    rects.push({
      id,
      x: Math.round(finite(record.x, 0)),
      y: Math.round(finite(record.y, 0)),
      w: Math.max(WINDOW_MIN_WIDTH, Math.round(finite(record.w, 360))),
      h: Math.max(WINDOW_MIN_HEIGHT, Math.round(finite(record.h, 260))),
      ...(record.maximized === true ? { maximized: true } : {}),
    });
  }
  if (!rects.length) return null;
  let cascade = 0;
  for (const id of ids) {
    if (seen.has(id)) continue;
    rects.push({ id, x: 48 + cascade * 32, y: 48 + cascade * 32, w: 360, h: 260 });
    cascade += 1;
  }
  return rects;
}
