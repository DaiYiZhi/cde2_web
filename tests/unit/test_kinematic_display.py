import json
import socket
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from cde2.dashboard.server import DashboardServer, _Client
from cde2.dashboard.feed import StreamCommandChannel, _read_jsonl_socket
from cde2.dashboard.state_wire import legacy_kinematics
from cde2.runtime.delivery import TCPSink
from cde2.runtime.state_frame import KinematicFrame, encode
from cde2.runtime.trajectory import TrajectorySchedule


def test_display_uses_catalog_order_and_preserves_absolute_precision():
    rows = np.array([[1.5e11 + .25, 0, 0, 0, 0, 0], [1.5e11, 0, 0, 0, 1, 0]])
    header = {"type": "state", "t": 10., "thrust_acceleration": {"ship": [0, .5, 0]}}
    data = encode(rows, 1., 8, header)
    frame = KinematicFrame.read(data, 8, 2)
    np.testing.assert_array_equal(rows, frame.rows)
    for malformed in (data[:-1], data + b"x"):
        with pytest.raises(ValueError):
            KinematicFrame.read(malformed, 8, 2)
    with pytest.raises(ValueError):
        KinematicFrame.read(data, 9, 2)
    server = DashboardServer()
    server.broadcast({"type": "init", "G": 1., "metadata_revision": 8, "bodies": [
        {"idx": 7, "id": "Ship", "body_id": "ship", "m": 0., "r": 1.},
        {"idx": 1, "id": "Source", "body_id": "source", "m": 1., "r": 1.}]})
    server.broadcast(frame)
    assert server._last_state is frame
    packet = json.loads(legacy_kinematics(frame, server._kinematic_bodies, server._gravity))
    ship, source = packet["bodies"]
    assert ship["x"] - source["x"] == .25 and ship["ngay"] == .5 and ship["gax"] == -16
    assert source["ngax"] == source["ngay"] == source["ngaz"] == 0
    client = _Client(kinematics=True)
    server._client_state[object()] = client
    server.broadcast(frame)
    assert client.outbox.pop().payload is data


def test_high_warp_control_uses_wall_clock_window():
    schedule = TrajectorySchedule(0.)
    assert schedule.boundary(0., SimpleNamespace(time_scale=100_000), 86_400.) == 5000.


def test_exact_output_serializes_current_rebound_rows_in_catalog_order():
    import rebound
    from cde2.streams.rebound import write_current_snapshot
    sim = rebound.Simulation()
    sim.add(m=1.)
    sim.add(x=1e10+.125, vy=-3.)
    args = SimpleNamespace(include_static_source=False, position_scale=2., _metadata_revision=5)
    received = []
    def capture(rows, scale, revision, header):
        received.append(KinematicFrame.read(encode(rows, scale, revision, header), revision, 1))
    write_current_snapshot(sim, args, SimpleNamespace(kinematics=True, write_kinematics=capture))
    assert received[0].rows.tolist() == [[2e10+.25, 0., 0., 0., -6., 0.]]
    assert received[0].header["sampling_kind"] == "exact-output-stops"
    assert received[0].header["thrust_acceleration"] == {}


def test_tcp_negotiation_preserves_binary_and_exact_event_order():
    packets = []
    channel = StreamCommandChannel()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        def receive():
            sock, _ = listener.accept()
            with sock:
                channel.attach(sock)
                _read_jsonl_socket(sock, packets.append, channel)

        reader = threading.Thread(target=receive, daemon=True)
        reader.start()
        with TCPSink(*listener.getsockname(), display=True) as sink:
            sink.write({"type": "create_bodies", "metadata_revision": 5, "bodies": [
                {"body_id": "ship", "source_index": 12}]})
            deadline = time.monotonic() + 2
            while not sink.kinematics and time.monotonic() < deadline:
                time.sleep(.005)
            assert sink.kinematics
            sink.write_kinematics([[1, 2, 3, 0, 0, 0]], 10., 5, {"type": "state", "t": 1.})
            sink.write({"type": "snapshot", "metadata_revision": 5, "time": 2., "sample_kind": 2, "bodies": []})
        reader.join(2)
    frames = [p for p in packets if isinstance(p, KinematicFrame) or p.get("type") == "state"]
    assert len(frames) == 2
    assert frames[0].rows.tolist() == [[10., 20., 30., 0., 0., 0.]]
    assert frames[1]["sample_kind"] == 2
