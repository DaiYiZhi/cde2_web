// Field order and the 24-byte little-endian prefix are shared with dashboard/state_wire.py.
export const LIVE_STATE_FORMAT = "cde2.live-state.v1";
export const KINEMATIC_FORMAT = "cde2.kinematics.v1";
export const ORBIT_KEYS = ["a", "e", "inc", "Omega", "omega", "f", "P", "n", "h", "d", "v", "rhill", "r_peri", "r_apo"];
const fields = ["x", "y", "z", "vx", "vy", "vz", "ax", "ay", "az", "gax", "gay", "gaz", "ngax", "ngay", "ngaz"];
const prefixSize = 24;
const rowBytes = 8 * (fields.length + ORBIT_KEYS.length);
const decoder = new TextDecoder("utf-8", { fatal: true });
const littleEndian = new Uint8Array(new Uint16Array([1]).buffer)[0] === 1;

type Body = Record<string, any>;
export interface LiveStateLayout {
  revision: number;
  bodies: Body[];
  kinematic?: boolean;
}

export function readStateLayout(packet: Body): LiveStateLayout {
  if (packet.format !== LIVE_STATE_FORMAT || !Number.isInteger(packet.revision) || packet.revision < 1
    || packet.revision > 0xffffffff || !Array.isArray(packet.bodies)
    || packet.bodies.some((row: Body) => !row || !Number.isInteger(row.idx))) throw new Error("Invalid live state layout");
  return { revision: packet.revision, bodies: packet.bodies.map((row: Body) => ({ ...row, orbit: {} })) };
}

export function isLiveState(buffer: ArrayBuffer): boolean {
  if (buffer.byteLength < 8) return false;
  const view = new DataView(buffer);
  return view.getUint32(0) === 0x43444532 && view.getUint32(4) === 0x504f5331; // CDE2POS1
}

export function isKinematicState(buffer: ArrayBuffer): boolean {
  if (buffer.byteLength < 8) return false;
  const view = new DataView(buffer);
  return view.getUint32(0) === 0x43444532 && view.getUint32(4) === 0x4b494e31; // CDE2KIN1
}

export function decodeLiveState(buffer: ArrayBuffer, layout: LiveStateLayout | null): Body {
  const view = new DataView(buffer);
  if (view.byteLength < prefixSize || !layout || view.getUint32(8, true) !== layout.revision)
    throw new Error("Missing live state layout");
  const count = view.getUint32(12, true), length = view.getUint32(16, true), offset = view.getUint32(20, true);
  if (count !== layout.bodies.length || !length || offset !== Math.ceil((prefixSize + length) / 8) * 8
    || offset + count * (layout.kinematic ? 48 : rowBytes) !== view.byteLength) throw new Error("Invalid live state frame length");
  const packet = JSON.parse(decoder.decode(new Uint8Array(buffer, prefixSize, length)));
  if (packet?.type !== "state" || packet.trajectory_events?.length || packet.sample_kind === 2)
    throw new Error("Invalid live state header");
  const values = littleEndian ? new Float64Array(buffer, offset) : null;
  let at = 0;
  // The Worker owns the latest rows. Published messages are structured-cloned and
  // history points own their coordinates. Reuse the row objects on this layout.
  for (const body of layout.bodies) {
    const n = layout.kinematic ? 6 : fields.length;
    for (let i = 0; i < n; i++) {
      const value = values ? values[at]! : view.getFloat64(offset + at*8, true);
      body[fields[i]!] = Number.isFinite(value) ? value : null;
      at++;
    }
    if (layout.kinematic) {
      const a = packet.thrust_acceleration?.[body.body_id];
      body.ngax = a?.[0] ?? 0; body.ngay = a?.[1] ?? 0; body.ngaz = a?.[2] ?? 0;
      continue;
    }
    for (const field of ORBIT_KEYS) {
      const value = values ? values[at]! : view.getFloat64(offset + at*8, true);
      body.orbit[field] = Number.isFinite(value) ? value : null;
      at++;
    }
  }
  return { ...packet, bodies: layout.bodies };
}
