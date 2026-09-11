import type { ManeuverNode, ManeuverReference, ManeuverPreview, Vector3 } from "../types/maneuvers";

export const subtract = (a: Vector3, b: Vector3): Vector3 => [a[0]-b[0], a[1]-b[1], a[2]-b[2]];
export const dot = (a: Vector3, b: Vector3): number => a[0]*b[0]+a[1]*b[1]+a[2]*b[2];
export const cross = (a: Vector3, b: Vector3): Vector3 => [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]];
function normalized(v: Vector3): Vector3 | null {
  const length = Math.hypot(...v);
  return length > 1e-14 && Number.isFinite(length) ? v.map((x) => x/length) as Vector3 : null;
}
export function rtn(r: Vector3, v: Vector3): [Vector3, Vector3, Vector3] | null {
  const radial = normalized(r), normal = normalized(cross(r,v));
  if (!radial || !normal) return null;
  const tangent = normalized(cross(normal,radial));
  return tangent ? [radial,tangent,normal] : null;
}
export function sample(times: ArrayLike<number>, points: Vector3[] | undefined, t: number): Vector3 | null {
  if (!points?.length || points.length !== times.length || t < times[0]! || t > times[times.length-1]!) return null;
  let lo = 0, hi = times.length-1;
  while (lo < hi) { const mid = (lo+hi) >>> 1; if (times[mid]! < t) lo = mid+1; else hi = mid; }
  if (!lo || times[lo] === t) return [...points[lo]!] as Vector3;
  const a = points[lo-1]!, b = points[lo]!, f = (t-times[lo-1]!)/(times[lo]!-times[lo-1]!);
  return a.map((x,i) => x+(b[i]!-x)*f) as Vector3;
}
export function basisAt(data: ManeuverReference | ManeuverPreview, body: string, reference: string, time: number): [Vector3,Vector3,Vector3] | null {
  const p = sample(data.times_s,data.tracks_m[body],time), r = sample(data.times_s,data.tracks_m[reference],time);
  const v = sample(data.times_s,data.velocities_m_s?.[body],time), rv = sample(data.times_s,data.velocities_m_s?.[reference],time);
  return p && r && v && rv ? rtn(subtract(p,r),subtract(v,rv)) : null;
}
/** Exact pre-event states, including when converting an inertial/VNB impulse. */
export function nodeBasis(node: ManeuverNode, reference: string): [Vector3,Vector3,Vector3] | null {
  if (node.reference_body_id === reference && node.basis_rtn) return node.basis_rtn;
  const state = node.reference_states?.[reference];
  return state ? rtn(subtract(node.position_m,state.position_m),subtract(node.velocity_m_s,state.velocity_m_s)) : null;
}
