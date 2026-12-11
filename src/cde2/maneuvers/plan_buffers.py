"""Numeric C ABI records shared by flight_core and sim_core maneuver plans."""
import ctypes as ct


class ThrustKey(ct.Structure):
    _fields_ = [("t", ct.c_double), ("value", ct.c_double)]


class DirectionKey(ct.Structure):
    _fields_ = [(name, ct.c_double) for name in ("t", "x", "y", "z")]


class SegmentInput(ct.Structure):
    _fields_ = ([(name, ct.c_double) for name in ("start", "duration", "isp", "dv")]
        + [(name, ct.c_uint32) for name in ("kind", "mode", "frame")]
        + [("reference", ct.c_int32), ("vector", ct.c_double*3), ("point", ct.c_double*3)]
        + [(name, ct.c_uint32) for name in ("thrust_offset", "thrust_count", "direction_offset", "direction_count")])


def plan_buffers(plan, references):
    thrust, directions, segments = [], [], []
    for s in plan.segments:
        d = s.direction
        segments.append(SegmentInput(s.start_s, s.duration_s, s.isp_s, s.delta_v_m_s,
            int(s.kind == "burn"), {"vector": 0, "frame": 0, "target": 1, "curve": 2}[d.mode],
            {"inertial": 0, "RTN": 1, "VNB": 2}[d.frame], references.get(d.reference_body_id, -1),
            (ct.c_double*3)(*d.vector), (ct.c_double*3)(*d.point_m), len(thrust), len(s.thrust_curve),
            len(directions), len(d.keys)))
        thrust.extend(ThrustKey(t, value) for t, value in s.thrust_curve)
        directions.extend(DirectionKey(t, *vector) for t, vector in d.keys)
    return ((SegmentInput * len(segments))(*segments), (ThrustKey * len(thrust))(*thrust),
            (DirectionKey * len(directions))(*directions))
