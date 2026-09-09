export type Vector3 = [number, number, number];
export type ManeuverFrame = "inertial" | "RTN" | "VNB";
export interface ThrustKey { t_s: number; thrust_n: number }
export interface DirectionKey { t_s: number; vector: Vector3 }
export interface ManeuverDirection {
  mode: "frame" | "vector" | "target" | "curve";
  frame: ManeuverFrame;
  reference_body_id: string;
  vector: Vector3;
  point_m: Vector3;
  keys: DirectionKey[];
}
export interface ManeuverSegment {
  id: string;
  kind: "burn" | "impulse";
  start_s: number;
  duration_s: number;
  isp_s: number;
  direction: ManeuverDirection;
  thrust_curve: ThrustKey[];
  delta_v_m_s: number;
}
export interface ManeuverPlan {
  schema: "cde2.maneuver-plan.v1";
  id: string;
  name: string;
  revision: number;
  body_id: string;
  scene_frame: string;
  segments: ManeuverSegment[];
}
export interface ManeuverNode {
  node_id: string;
  segment_id: string;
  plan_id: string;
  revision: number;
  body_id: string;
  time_s: number;
  kind: "burn" | "impulse";
  position_m: Vector3;
  velocity_m_s: Vector3;
  direction_inertial: Vector3;
  basis_rtn: [Vector3, Vector3, Vector3] | null;
  reference_body_id: string;
  delta_v_m_s: number;
  duration_s: number;
  editable: { time: boolean; delta_v: boolean; direction: boolean };
}
export interface ManeuverPreview {
  time_s: number;
  times_s: number[];
  tracks_m: Record<string, Vector3[]>;
  nodes: ManeuverNode[];
  final_states: Record<string, [Vector3, Vector3]>;
  crafts: CraftManeuverState[];
}
export interface CraftManeuverState {
  body_id: string;
  dry_mass_kg: number;
  fuel_mass_kg: number;
  status: "idle" | "scheduled" | "running" | "completed" | "failed" | "aborted";
  plan: ManeuverPlan | null;
  start_time_s: number | null;
  segment_id: string | null;
  thrust_n: number;
  pending_revision: number | null;
  error: string;
}
export interface ManeuverCapabilities {
  enabled: boolean;
  reason: string;
  scene_frame: string;
  meters_per_unit: number | null;
  target_ids: string[];
}
export interface ManeuverEditorSnapshot {
  schema: "cde2.maneuver-editor.v1";
  plan: ManeuverPlan;
  effectiveTimeS: number;
  selectedSegmentId: string;
  nodes: ManeuverNode[];
  preview: ManeuverPreview | null;
  canConfirm: boolean;
  error: string;
}
/** Renderer-independent extension point for orbital picking and KSP-style gizmos.
 * All positions are SI in the scene inertial frame. A renderer must transform
 * them into its view frame; it never writes a spacecraft position or velocity.
 */
export interface ManeuverEditorPort {
  snapshot(): ManeuverEditorSnapshot;
  subscribe(listener: (snapshot: ManeuverEditorSnapshot) => void): () => void;
  selectNode(segmentId: string): void;
  addNode(timeS: number, kind: "burn" | "impulse"): string;
  removeNode(segmentId: string): void;
  setNodeTime(segmentId: string, timeS: number): void;
  setNodeDeltaV(segmentId: string, components: { radial: number; prograde: number; normal: number }, referenceBodyId: string): void;
  setNodeDirection(segmentId: string, direction: ManeuverDirection): void;
  beginGesture(): void;
  cancelGesture(): void;
  endGesture(): void;
  preview(): void;
  confirm(): void;
  abort(): void;
}
