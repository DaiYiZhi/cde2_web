from __future__ import annotations

import json
import sys
import struct
from array import array
from typing import Any, Iterable


BINARY_HEADER_MAGIC = b"CDE2BIN1"
FUTURE_MAGIC = b"CDE2FT1\x00"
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

    header = {
        "type": "future_trails",
        "schema": packet.get("schema", ""),
        "t": packet.get("time", packet.get("t0", 0.0)),
        "t0": packet.get("t0", packet.get("time", 0.0)),
        "horizon": packet.get("horizon", 0.0),
        "dt": packet.get("dt", 0.0),
        "source": packet.get("source", "unknown"),
        "trails": trails,
        **{key: packet[key] for key in ("sampling_kind", "trajectory_id", "trajectory_events", "sample_kinds") if key in packet},
    }
    return _encode_future_header_and_data(header, data)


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
            data = array("d")
            trails = []
            for body_id, index in indices.items():
                points = np.empty((len(times), 4), dtype="<f8")
                points[:, 0] = times
                points[:, 1:] = states[:, ids.index(body_id), :3]*factor
                trails.append({"idx": index, "id": body_id, "kind": "native",
                               "offset": len(data)//4, "count": len(times)})
                chunk = array("d")
                chunk.frombytes(points.tobytes())
                if sys.byteorder != "little":
                    chunk.byteswap()
                data.extend(chunk)
            return _encode_future_header_and_data({"type": "future_trails", "schema": "rebound.jolt.kinematic.v1",
                "t": times[0], "t0": times[0], "horizon": horizon, "dt": dt,
                "source": "native", "trails": trails, **metadata}, data)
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
    data = array("d")
    trails = []
    for trail in trail_arrays:
        values = trail.get("values")
        if not isinstance(values, array):
            values = array("d", values or [])
        offset = len(data) // 4
        data.extend(values)
        trails.append(
            {
                "idx": trail.get("idx", 0),
                "id": trail.get("id", ""),
                "kind": trail.get("kind", "prediction"),
                "offset": offset,
                "count": len(values) // 4,
            }
        )
    return _encode_future_header_and_data(
        {
            "type": "future_trails",
            "schema": schema,
            "t": time_value,
            "t0": t0,
            "horizon": horizon,
            "dt": dt,
            "source": source,
            "trails": trails,
            **(metadata or {}),
        },
        data,
    )


def _encode_future_header_and_data(header: dict[str, Any], data: array) -> bytes:
    header_bytes = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    data_offset = HEADER_PREFIX.size + len(header_bytes)
    padding = (-data_offset) % 8
    data_offset += padding
    if data.itemsize != 8 or data.typecode != "d":
        data = array("d", data)
    if sys.byteorder != "little":
        data.byteswap()
    data_bytes = data.tobytes()
    return HEADER_PREFIX.pack(FUTURE_MAGIC, len(header_bytes), data_offset) + header_bytes + (b"\x00" * padding) + data_bytes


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
