import type { PanelLayoutNode } from "../types/dashboard";

/** A rectangle in CSS pixels relative to the dashboard shell (and the full-screen canvas). */
export interface SceneRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface GridCellRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface EmptyRectOptions {
  columns: number;
  rowStart: number;
  rowEnd: number;
  cellWidth: number;
  cellHeight: number;
  minColumns?: number;
  minRows?: number;
}

/**
 * Finds the panel-free grid rectangle within [rowStart, rowEnd) whose shorter
 * pixel side is largest, breaking ties by cell area. Thin strips between
 * panels therefore never win over a usable viewing area.
 */
export function largestEmptyRect(nodes: readonly PanelLayoutNode[], options: EmptyRectOptions): GridCellRect | null {
  const { columns, rowStart, rowEnd, cellWidth, cellHeight } = options;
  const minColumns = Math.max(1, options.minColumns ?? 1);
  const minRows = Math.max(1, options.minRows ?? 1);
  const rows = rowEnd - rowStart;
  if (columns <= 0 || rows <= 0) return null;
  const stride = columns + 1;
  const occupiedBefore = new Uint32Array(stride * (rows + 1));
  const occupied = new Uint8Array(columns * rows);
  for (const node of nodes) {
    for (let y = Math.max(rowStart, node.y); y < Math.min(rowEnd, node.y + node.h); y += 1) {
      for (let x = Math.max(0, node.x); x < Math.min(columns, node.x + node.w); x += 1) occupied[(y - rowStart) * columns + x] = 1;
    }
  }
  for (let y = 0; y < rows; y += 1) {
    for (let x = 0; x < columns; x += 1) {
      occupiedBefore[(y + 1) * stride + x + 1] = occupied[y * columns + x]!
        + occupiedBefore[y * stride + x + 1]!
        + occupiedBefore[(y + 1) * stride + x]!
        - occupiedBefore[y * stride + x]!;
    }
  }
  const count = (x0: number, y0: number, x1: number, y1: number): number => occupiedBefore[y1 * stride + x1]!
    - occupiedBefore[y0 * stride + x1]! - occupiedBefore[y1 * stride + x0]! + occupiedBefore[y0 * stride + x0]!;

  let best: GridCellRect | null = null;
  let bestScore = -1;
  let bestArea = -1;
  for (let y0 = 0; y0 < rows; y0 += 1) {
    for (let x0 = 0; x0 + minColumns <= columns; x0 += 1) {
      // Occupancy only grows with height and width, so both loops stop at the first panel.
      for (let y1 = y0 + minRows; y1 <= rows; y1 += 1) {
        if (count(x0, y0, x0 + minColumns, y1) > 0) break;
        for (let x1 = x0 + minColumns; x1 <= columns; x1 += 1) {
          if (count(x0, y0, x1, y1) > 0) break;
          const w = x1 - x0;
          const h = y1 - y0;
          const score = Math.min(w * cellWidth, h * cellHeight);
          if (score > bestScore || (score === bestScore && w * h > bestArea)) {
            best = { x: x0, y: y0 + rowStart, w, h };
            bestScore = score;
            bestArea = w * h;
          }
        }
      }
    }
  }
  return best;
}

export function sameSceneRect(left: SceneRect | null, right: SceneRect | null, tolerance = 1): boolean {
  if (!left || !right) return left === right;
  return Math.abs(left.x - right.x) <= tolerance && Math.abs(left.y - right.y) <= tolerance
    && Math.abs(left.width - right.width) <= tolerance && Math.abs(left.height - right.height) <= tolerance;
}
