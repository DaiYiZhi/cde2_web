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
  reference_states?: Record<string, { position_m: Vector3; velocity_m_s: Vector3 }>;
  duration_s: number;
  editable: { time: boolean; delta_v: boolean; direction: boolean };
}
export interface ManeuverPreview {
  trajectory_chunks?: import("../domain/trajectoryChunks").TrajectoryChunk[];
  trajectory_events?: import("../domain/trajectoryChunks").TrajectoryEvent[];
  sampling_kind?: string;
  authoritative_time_s?: number;
  purpose?: ManeuverPredictionPurpose;
  edit_revision?: number;
  snapshot_id?: string;
  time_s: number;
  times_s: number[];
  tracks_m: Record<string, Vector3[]>;
  nodes: ManeuverNode[];
  final_states: Record<string, [Vector3, Vector3]>;
  crafts: CraftManeuverState[];
  velocities_m_s?: Record<string, Vector3[]>;
  coverage_start_s?: number;
  coverage_end_s?: number;
  requested_end_s?: number;
  complete?: boolean;
  timings_ms?: Record<string, number>;
}
export type ManeuverPredictionPurpose = "interactive" | "confirm";
export interface ManeuverPredictionFeedback {
  purpose: ManeuverPredictionPurpose | null;
  phase: "idle" | "queued" | "running" | "progress" | "ready";
  desiredRevision: number;
  displayedRevision: number;
  gestureActive: boolean;
  inputToResultMs: number | null;
  requestLatencyMs: number | null;
}
export interface ManeuverReference {
  trajectory_chunks?: import("../domain/trajectoryChunks").TrajectoryChunk[];
  trajectory_events?: import("../domain/trajectoryChunks").TrajectoryEvent[];
  time_s: number;
  times_s: number[];
  tracks_m: Record<string, Vector3[]>;
  velocities_m_s: Record<string, Vector3[]>;
  reference_body_id: string;
  view_reference_body_id: string;
  before_segment_id: string;
}
export interface CraftManeuverState {
  entity_revision?: number;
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
  reference_query?: boolean;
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

export interface ManeuverInteractionSnapshot extends ManeuverEditorSnapshot {
  version: number;
  online: boolean;
  gestureOwner: string;
  visual: boolean;
  placementKind: "burn" | "impulse";
  mode: "paused" | "scheduled";
  replaceActive: boolean;
  referenceBodyId: string;
  viewReferenceBodyId: string;
  reference: ManeuverReference | null;
  referenceFresh: boolean;
  displayPreview: ManeuverPreview | null;
  previousDisplayPreview?: ManeuverPreview | null;
  predictionFeedback?: ManeuverPredictionFeedback;
  previewStale: boolean;
  canPreview: boolean;
  planningReady: boolean;
  busy: boolean;
  awaitingPause: boolean;
  runtimeTime: number;
  instanceId: string;
  contextRevision: number;
  capabilities: ManeuverCapabilities;
  bodies: Array<{ id: string; label: string }>;
  targets: Array<{ id: string; label: string }>;
  currentCraft: CraftManeuverState | null;
  active: boolean;
  samples: number;
  horizon: number;
  metersToRaw: number;
  notice: string;
  savedPlans: Array<{ id: string; name: string; revision: number }>;
}
export type ManeuverEditCommand =
  | { op: "begin" | "end" | "cancel" | "preview" | "confirm" | "abort" | "pause" | "remaining" | "save" | "list" | "focus" | "convert" }
  | { op: "select" | "remove" | "load"; id: string }
  | { op: "add"; time: number; kind: "burn" | "impulse" }
  | { op: "time"; id: string; time: number }
  | { op: "delta"; id: string; value: Vector3; reference: string }
  | { op: "direction"; id: string; value: Vector3; reference: string }
  | { op: "duration"; id: string; duration: number }
  | { op: "segment"; id: string; patch: Partial<ManeuverSegment> }
  | { op: "settings"; patch: Partial<{ name: string; body: string; reference: string; placementKind: "burn" | "impulse"; mode: "paused" | "scheduled"; effective: number; samples: number; horizon: number }> }
  | { op: "visual"; enabled: boolean }
  | { op: "new"; empty?: boolean }
  | { op: "import"; plan: unknown };
/** Async UI facade. An ACK means applied/dispatched by the owning window,
 * not accepted by the flight runtime. Tokens never leave that owner. */
export interface ManeuverInteractionPort {
  windowId: string;
  snapshot(): ManeuverInteractionSnapshot;
  subscribe(listener: (snapshot: ManeuverInteractionSnapshot) => void): () => void;
  execute(command: ManeuverEditCommand): Promise<unknown>;
  beginGesture(): Promise<void>;
  endGesture(): Promise<void>;
  cancelGesture(): Promise<void>;
  addNode(time: number, kind: "burn" | "impulse"): Promise<string>;
  /** Internal rendering only: large prediction arrays are shared immutable data.
   * Consumers MUST NOT mutate these snapshots. Public snapshot/subscribe clone. */
  readonlyState?: {
    snapshot(): ManeuverInteractionSnapshot;
    subscribe(listener: (snapshot: ManeuverInteractionSnapshot) => void): () => void;
  };
}
