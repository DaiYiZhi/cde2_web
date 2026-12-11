from __future__ import annotations

import json
import sys
import struct
from array import array
from typing import Any, Iterable


BINARY_HEADER_MAGIC = b"CDE2BIN1"
FUTURE_MAGIC = b"CDE2FT1\x00"
FUTURE_MAGIC_V2 = b"CDE2FT2\x00"
HEADER_PREFIX = struct.Struct("<8sII")


def _num(value: Any, fallback: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _point_values(point: Any) -> tuple[float, float, float, float] | None:
    if isinstance(point, (list, tuple)):
        if len(point) >= 4:
            return (_num(point[0]), _num(point[1]), _num(point[2]), _num(point[3]))
        if len(point) >= 3:
            return (0.0, _num(point[0]), _num(point[1]), _num(point[2]))
        return None
    if isinstance(point, dict):
        pos = point.get("position") or point.get("pos")
        if isinstance(pos, (list, tuple)) and len(pos) >= 3:
            return (_num(point.get("t", point.get("time"))), _num(pos[0]), _num(pos[1]), _num(pos[2]))
        return (
            _num(point.get("t", point.get("time"))),
            _num(point.get("x")),
            _num(point.get("y")),
            _num(point.get("z")),
        )
    return None


def encode_future_trails_packet(packet: dict[str, Any]) -> bytes:
    data = array("d")
    trails = []
    for trail in packet.get("trails", []) or []:
        offset = len(data) // 4
        count = 0
        for point in trail.get("points", []) or []:
            values = _point_values(point)
            if values is None:
                continue
            data.extend(values)
            count += 1
        trails.append(
            {
                "idx": trail.get("source_index", trail.get("idx", 0)),
                "id": trail.get("body_id", trail.get("id", "")),
                "kind": trail.get("kind", "prediction"),
                "offset": offset,
                "count": count,
            }
        )

    if sys.byteorder != "little":
        data.byteswap()
    return _pack_tracks(trails, data, schema=packet.get("schema", ""), source=packet.get("source", "unknown"),
                        time_value=packet.get("time", packet.get("t0", 0.0)),
                        t0=packet.get("t0", packet.get("time", 0.0)), horizon=packet.get("horizon", 0.0),
                        dt=packet.get("dt", 0.0), metadata={key: packet[key] for key in
                        ("sampling_kind", "trajectory_id", "trajectory_events", "sample_kinds") if key in packet})


def packet_from_prediction(preview: dict[str, Any], indices: dict[str, int], factor: float,
                           *, binary: bool) -> dict[str, Any] | bytes:
    """Pack a completed physical prediction inside its isolated worker.

    Binary points retain Float64 time/position and the existing CDE2FT1 layout.
    Do not build nested point lists on the authoritative flight loop.
    """
    times = preview["times_s"]
    metadata = {key: preview[key] for key in ("sampling_kind", "trajectory_id", "sample_kinds") if key in preview}
    metadata["trajectory_events"] = [{**event, **{side: {
        body: [[float(v)*factor for v in vector] for vector in state]
        for body, state in event[side].items() if body in indices
    } for side in ("left", "right")}} for event in preview.get("trajectory_events", [])]
    horizon = times[-1] - times[0]
    dt = horizon / (len(times) - 1)
    if "_trajectory" in preview:
        import numpy as np
        ids, _required, states = preview["_trajectory"]
        if binary:
            # The simulation is time-major. Write the wire's body-major layout once.
            points = np.empty((len(indices), len(times), 4), dtype="<f8")
            points[:, :, 0] = times
            if list(indices) == list(ids):
                np.multiply(states[:, :, :3].transpose(1, 0, 2), factor, out=points[:, :, 1:])
            else:
                slots = {body_id: slot for slot, body_id in enumerate(ids)}
                for body_id, track in zip(indices, points):
                    np.multiply(states[:, slots[body_id], :3], factor, out=track[:, 1:])
            trails = [{"idx": index, "id": body_id, "kind": "native", "offset": slot*len(times), "count": len(times)}
                      for slot, (body_id, index) in enumerate(indices.items())]
            return _pack_tracks(trails, points.reshape(-1), schema="rebound.jolt.kinematic.v1", source="native",
                                time_value=times[0], t0=times[0], horizon=horizon, dt=dt, metadata=metadata)
        preview = {**preview, "tracks_m": {body: states[:, i, :3] for i, body in enumerate(ids)}}
    if binary:
        def arrays():
            for body_id, index in indices.items():
                values = array("d")
                for t, point in zip(times, preview["tracks_m"].get(body_id, [])):
                    values.extend((t, point[0]*factor, point[1]*factor, point[2]*factor))
                yield {"id": body_id, "idx": index, "kind": "native", "values": values}
        return encode_future_trails_arrays(schema="rebound.jolt.kinematic.v1", source="native",
            time_value=times[0], t0=times[0], horizon=horizon, dt=dt, trail_arrays=arrays(), metadata=metadata)
    trails = [{"body_id": body_id, "idx": index, "source_index": index, "kind": "native",
               "points": [[t, *(v*factor for v in point)] for t, point in zip(times, preview["tracks_m"].get(body_id, []))]}
              for body_id, index in indices.items()]
    return {"type": "future_trails", "schema": "rebound.jolt.kinematic.v1", "source": "native",
            "time": times[0], "t0": times[0], "horizon": horizon, "dt": dt, "trails": trails, **metadata}


def encode_future_trails_arrays(
    *,
    schema: str,
    source: str,
    time_value: float,
    t0: float,
    horizon: float,
    dt: float,
    trail_arrays: Iterable[dict[str, Any]],
    metadata: dict[str, Any] | None = None,
) -> bytes:
    return _encode_arrays(trail_arrays, 4, FUTURE_MAGIC, schema=schema, source=source, time_value=time_value,
                          t0=t0, horizon=horizon, dt=dt, metadata=metadata)


def encode_future_trails_hermite_arrays(*, schema: str, source: str, time_value: float, t0: float,
                                        horizon: float, dt: float, trail_arrays: Iterable[dict[str, Any]],
                                        metadata: dict[str, Any] | None = None) -> bytes:
    """Each little-endian row holds time, position and its derivative with respect to seconds."""
    return _encode_arrays(trail_arrays, 7, FUTURE_MAGIC_V2, schema=schema, source=source, time_value=time_value,
                          t0=t0, horizon=horizon, dt=dt, metadata=metadata)


def _encode_arrays(trail_arrays, width, magic, **header):
    import numpy as np
    data = bytearray()
    trails = []
    for trail in trail_arrays:
        values = trail.get("values")
        if values is None:
            values = ()
        if not isinstance(values, (np.ndarray, array, list, tuple, memoryview)):
            values = np.fromiter(values, dtype="<f8")
        values = np.ascontiguousarray(values, dtype="<f8").reshape(-1)
        if values.size % width:
            raise ValueError("Incomplete future trail node")
        offset = len(data) // (8 * width)
        # A producer may reuse the same writable array for its next trail.
        data.extend(memoryview(values).cast("B"))
        trails.append(
            {
                "idx": trail.get("idx", 0),
                "id": trail.get("id", ""),
                "kind": trail.get("kind", "prediction"),
                "offset": offset,
                "count": values.size // width,
            }
        )
    return _pack_tracks(trails, data, magic=magic, **header)


def _pack_tracks(trails, data, *, schema, source, time_value, t0, horizon, dt, metadata, magic=FUTURE_MAGIC):
    header = {"type": "future_trails", "schema": schema, "t": time_value, "t0": t0, "horizon": horizon,
              "dt": dt, "source": source, "trails": trails, **(metadata or {})}
    header_bytes = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    data_offset = HEADER_PREFIX.size + len(header_bytes)
    padding = (-data_offset) % 8
    data_offset += padding
    return b"".join((HEADER_PREFIX.pack(magic, len(header_bytes), data_offset),
                     header_bytes, bytes(padding), memoryview(data).cast("B")))


def binary_envelope(payload: bytes) -> bytes:
    return BINARY_HEADER_MAGIC + b" " + str(len(payload)).encode("ascii") + b"\n" + payload


def should_write_binary_future(mode: str, future_wire_format: str) -> bool:
    fmt = str(future_wire_format or "auto").lower()
    return fmt == "binary" or (fmt == "auto" and mode == "tcp")


def maybe_encode_future_packet(packet: dict[str, Any], *, mode: str, future_wire_format: str) -> bytes | None:
    if packet.get("type") != "future_trails":
        return None
    if not should_write_binary_future(mode, future_wire_format):
        return None
    return encode_future_trails_packet(packet)


def is_binary_envelope_line(line: bytes) -> bool:
    return line.startswith(BINARY_HEADER_MAGIC + b" ")


def binary_payload_length(line: bytes) -> int | None:
    if not is_binary_envelope_line(line):
        return None
    try:
        return int(line[len(BINARY_HEADER_MAGIC) + 1:].strip())
    except ValueError:
        return None
