import * as THREE from "three";
import { toSceneAxes } from "./viewCoordinates";
import type { ViewerFrame } from "../types/dashboard";
import type { ManeuverPreview, ManeuverReference, Vector3 } from "../types/maneuvers";

type Track = ManeuverPreview | ManeuverReference;
export type ProjectedManeuverPoint = { time: number; x: number; y: number };
export type ManeuverTrackHit = ProjectedManeuverPoint & { distance: number };
type Segment = { a: ProjectedManeuverPoint; b: ProjectedManeuverPoint; index: number; minX: number; maxX: number; minY: number; maxY: number };
export interface ManeuverProjection {
  points: Array<ProjectedManeuverPoint | null>;
  segments: Segment[];
  path(minimum: number, maximum?: number): string;
}

/** Identity is a prediction version; all other inputs describe its view transform. */
export function createManeuverProjectionCache() {
  const cache = new WeakMap<Track, Map<string, ManeuverProjection>>();
  const blockCache = new WeakMap<object, Map<string, Array<ProjectedManeuverPoint | null>>>();
  return {
    get(data: Track, frame: ViewerFrame, camera: THREE.Camera, body: string, reference: string,
      metersToRaw: number, width: number, height: number): ManeuverProjection {
      const origin = frame.focusOrigin || [0, 0, 0];
      const key = JSON.stringify([body, reference, frame.focusName, origin, frame.scale, metersToRaw, width, height,
        camera.projectionMatrix.elements, camera.matrixWorld.elements]);
      let versions = cache.get(data);
      const cached = versions?.get(key);
      if (cached) return cached;
      const world = new THREE.Vector3();
      const project = (point: Vector3, referencePoint: Vector3 | undefined, time: number | undefined): ProjectedManeuverPoint | null => {
        if (!referencePoint || time === undefined) return null;
        const relative = point.map((value, axis) => ((value - referencePoint[axis]!) * metersToRaw - origin[axis]!) * frame.scale) as Vector3;
        world.set(...toSceneAxes(relative)).project(camera);
        if (![world.x, world.y, world.z].every(Number.isFinite) || world.z < -1 || world.z > 1) return null;
        return { time, x: (world.x + 1) * width / 2, y: (1 - world.y) * height / 2 };
      };
      // Stable sealed chunks survive successive progress packets. Only new
      // chunks or a changed view require world-to-screen transformations.
      const blocks = data.trajectory_chunks || [data];
      let points: Array<ProjectedManeuverPoint | null> = [];
      for (const block of blocks) {
        let views = blockCache.get(block);
        let projected = views?.get(key);
        if (!projected) {
          const referencePoints = reference ? block.tracks_m[reference] : undefined;
          projected = (block.tracks_m[body] || []).map((point, index) =>
            project(point, reference ? referencePoints?.[index] : [0, 0, 0], block.times_s[index]));
          if (!views) { views = new Map(); blockCache.set(block, views); }
          if (views.size >= 2) views.delete(views.keys().next().value!);
          views.set(key, projected);
        }
        points.push(...projected);
      }
      const events = data.trajectory_events || [];
      if (events.length) {
        const times = blocks.flatMap(block => block.times_s);
        const eventTimes = new Set(events.map(event => event.time_s));
        const entries = points.map((point, index) => ({ time: times[index]!, point }))
          .filter(entry => !eventTimes.has(entry.time));
        for (const event of events) for (const side of ["left", "right"] as const) {
          const state = event[side][body], ref = reference ? event[side][reference]?.[0] : [0, 0, 0] as Vector3;
          if (state) entries.push({ time: event.time_s, point: project(state[0], ref, event.time_s) });
        }
        entries.sort((a, b) => a.time-b.time);
        points = entries.map(entry => entry.point);
      }
      const segments: Segment[] = [];
      for (let index = 1; index < points.length; index++) {
        const a = points[index - 1], b = points[index];
        if (a && b && b.time > a.time) segments.push({ a, b, index, minX: Math.min(a.x, b.x), maxX: Math.max(a.x, b.x), minY: Math.min(a.y, b.y), maxY: Math.max(a.y, b.y) });
      }
      let pathMinimum = NaN, pathMaximum = NaN, pathValue = "";
      const result: ManeuverProjection = { points, segments, path(minimum, maximum = Infinity) {
        if (minimum === pathMinimum && maximum === pathMaximum) return pathValue;
        let previousIndex = -1;
        pathValue = ""; pathMinimum = minimum; pathMaximum = maximum;
        for (const {a,b,index} of segments) {
          if (b.time < minimum || a.time > maximum) continue;
          const first = Math.max(a.time,minimum), last = Math.min(b.time,maximum);
          if (last <= first) continue;
          const at = (time:number) => {
            const fraction=(time-a.time)/(b.time-a.time || 1);
            return (a.x+(b.x-a.x)*fraction).toFixed(2)+" "+(a.y+(b.y-a.y)*fraction).toFixed(2);
          };
          if (index !== previousIndex+1) pathValue += " M "+at(first);
          pathValue += " L "+at(last); previousIndex=index;
        }
        return pathValue;
      } };
      if (!versions) { versions = new Map(); cache.set(data, versions); }
      // A drag can retain its original frame while telemetry advances the view.
      if (versions.size >= 2) versions.delete(versions.keys().next().value!);
      versions.set(key, result);
      return result;
    },
  };
}

export function pickManeuverProjection(projection: ManeuverProjection, x: number, y: number,
  minimum: number, maximum = Infinity, sampleInterval = 0): ManeuverTrackHit[] {
  const hits: Array<ManeuverTrackHit & { index: number }> = [];
  for (const { a, b, index, minX, maxX, minY, maxY } of projection.segments) {
    if (b.time < minimum || a.time > maximum || x < minX - 10 || x > maxX + 10 || y < minY - 10 || y > maxY + 10) continue;
    const dx = b.x - a.x, dy = b.y - a.y, length = dx * dx + dy * dy;
    if (length < 1e-10) continue;
    let fraction = Math.max(0, Math.min(1, ((x - a.x) * dx + (y - a.y) * dy) / length));
    const time = Math.max(minimum, Math.min(maximum, a.time + (b.time - a.time) * fraction));
    fraction = (time - a.time) / (b.time - a.time || 1);
    const px = a.x + fraction * dx, py = a.y + fraction * dy, distance = Math.hypot(x - px, y - py);
    if (distance <= 10 && time >= minimum && time <= maximum) hits.push({ time, distance, x: px, y: py, index });
  }
  // Preserve distinct time branches at projected crossings and turning points.
  return hits.filter((hit, index) => {
    const a = hits[index - 1], b = hits[index + 1];
    return (!a || a.index !== hit.index - 1 || a.distance >= hit.distance - 1e-7)
      && (!b || b.index !== hit.index + 1 || b.distance >= hit.distance - 1e-7);
  }).sort((a, b) => a.distance - b.distance).filter((hit, index, list) =>
    !list.slice(0, index).some(previous => Math.abs(previous.time - hit.time) < Math.max(1e-6, sampleInterval * 1.5)));
}
