"""P2 fault injection: ordered chunks, bounded IPC and real TCP recovery."""
import copy
import json
import multiprocessing as mp
import pickle
import socket
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from cde2.dashboard.feed import _read_jsonl_socket
from cde2.maneuvers.delivery import SCHEMA, ChunkReader, ChunkWriter, DeliveryLost, send_frame
from cde2.maneuvers.service import ManeuverService
from cde2.maneuvers.preview import FrozenSnapshot, PredictionWorker, _child, calculate
from cde2.runtime.delivery import TCPSink
from tests.unit.test_native_maneuvers import flight, definition


def frames(count=512):
    output = []
    def send(value):
        data = pickle.dumps(value, protocol=5)
        output.append(pickle.loads(data))
        return len(data)
    writer = ChunkWriter("job", "generation", send)
    for start in range(0, count, 8):
        end = min(count, start+8)
        writer.emit({"times_s": list(range(start, end)), "start_index": start,
            "_trajectory": (("ship",), ("ship",), np.arange(start*6, end*6, dtype=float).reshape(-1, 1, 6)),
            "coverage_start_s": 0, "coverage_end_s": end-1, "complete": end == count},
            "preview", terminal=end == count)
    return output


def test_delta_bytes_scale_linearly_and_final_is_not_a_second_trajectory():
    small, large = frames(256), frames(2048)
    assert sum(len(pickle.dumps(x)) for x in large) < 8.2*sum(len(pickle.dumps(x)) for x in small)
    reader = ChunkReader("job", "generation")
    for frame in large:
        result = reader.accept(frame)
    assert not result["progress"] and result["preview"]["complete"]
    np.testing.assert_array_equal(result["preview"]["_trajectory"][2].ravel(), np.arange(2048*6))
    assert "_trajectory" not in large[-1]["value"]
    assert not result["preview"]["_trajectory"][2].flags.writeable


@pytest.mark.parametrize("fault", ["missing_last", "final_early", "duplicate", "reordered", "generation", "entities", "coverage", "nan"])
def test_bad_chunk_never_publishes_complete(fault):
    values = frames(24)
    if fault == "missing_last": del values[-2]
    if fault == "final_early": values = [values[-1], *values[:-1]]
    if fault == "duplicate": values.insert(1, copy.deepcopy(values[0]))
    if fault == "reordered": values[0], values[1] = values[1], values[0]
    if fault == "generation": values[1]["generation"] = "old"
    if fault == "entities": values[-1]["body_ids"] = ("other",)
    if fault == "coverage": values[-1]["coverage"] = [0, 999]
    if fault == "nan": values[0]["value"]["_trajectory"][2][0, 0, 0] = np.nan
    reader = ChunkReader("job", "generation")
    with pytest.raises(ValueError):
        for value in values:
            assert reader.accept(value).get("progress", False)


def test_terminal_and_cancelled_generations_reject_late_chunks():
    values = frames(8)
    reader = ChunkReader("job", "generation")
    for value in values: reader.accept(value)
    with pytest.raises(ValueError): reader.accept(values[0])
    cancelled = ChunkReader("job", "generation")
    cancelled.closed = True
    with pytest.raises(ValueError): cancelled.accept(values[0])


def test_stopped_ipc_reader_has_finite_write_budget():
    reader, writer = mp.Pipe(duplex=False)
    try:
        start = time.monotonic()
        with pytest.raises(DeliveryLost):
            send_frame(writer, {"value": b"x"*1024*1024}, timeout=.05)
        assert time.monotonic()-start < .5
    finally:
        reader.close(); writer.close()


def test_worker_stops_after_a_partial_frame_instead_of_appending_an_error():
    runtime = flight()
    reader, writer = mp.Pipe(duplex=False)
    frozen = FrozenSnapshot.seal(runtime.snapshot())
    # A result larger than the pipe buffer, owned by a reader that never polls.
    request = {"samples": 8192, "horizon_s": 100, "required_body_ids": ["ship"],
               "snapshot_id": frozen.identity, "_send_timeout": .05}
    try:
        _child(writer, frozen, request)  # Returns; neither raises nor blocks.
        assert reader.poll(1)
        with pytest.raises((EOFError, OSError)):
            reader.recv_bytes()
    finally:
        reader.close()
    assert runtime.sim.t == 0


def test_real_worker_output_and_repeated_generations_match_direct_calculation():
    runtime = flight()
    request = {"samples": 256, "horizon_s": 100, "required_body_ids": ["ship"], "purpose": "confirm"}
    expected = calculate(runtime.snapshot(), request, array_output=True)
    worker = PredictionWorker()
    try:
        original_pid = worker.process.pid
        superseded = worker.submit(runtime.snapshot(), {**request, "samples": 8192})
        superseded.close()
        assert worker.process.pid == original_pid and worker.process.is_alive() and not worker.closed
        for _ in range(100):
            job = worker.submit(runtime.snapshot(), request)
            deadline = time.monotonic()+15
            while time.monotonic() < deadline:
                value = job.poll()
                if value is not None and not value.get("progress"):
                    break
                time.sleep(.001)
            assert value and value["ok"], value
            np.testing.assert_array_equal(value["preview"]["_trajectory"][2], expected["_trajectory"][2])
            assert worker.mailbox.pending_bytes == 0
            assert not worker.mailbox.messages and not worker.mailbox.assembler.parts
    finally:
        worker.close(wait=True)
    assert not worker.mailbox.reader.is_alive()


def test_request_result_query_does_not_repeat_commit_and_expiry_requires_resync():
    runtime = flight()
    service = ManeuverService(lambda: runtime, end_time=1000)
    command = {"command": "maneuver.abort", "request_id": "committed", "body_id": "ship", "stream_instance_id": service.instance_id}
    original = service.handle(command, 0)
    revision = service.context_revision
    query = {"command": "maneuver.result", "request_id": "query", "target_request_id": "committed", "stream_instance_id": service.instance_id}
    result = service.handle(query, 0)
    assert result["delivery_status"] == "known" and result["result"] == original
    assert service.context_revision == revision
    service.results.pop("committed")
    result = service.handle({**query, "request_id": "expired"}, 0)
    assert result["delivery_status"] == "resync_required" and result["result"] is None
    assert result["state"]["context_revision"] == revision


def listener():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0)); sock.listen(); sock.settimeout(3)
    return sock


def test_pre_encoding_coalescing_preserves_reliable_barriers_and_ownership(monkeypatch):
    from cde2.runtime import delivery
    entered, release = threading.Event(), threading.Event()
    original = delivery.json.dumps
    def encode(value, **kwargs):
        if value.get("type") == "hold":
            entered.set(); assert release.wait(3)
        return original(value, **kwargs)
    monkeypatch.setattr(delivery.json, "dumps", encode)
    with listener() as server:
        sink = TCPSink(*server.getsockname(), display=True)
        client, _ = server.accept()
        try:
            sink.write({"type": "hold"})
            assert entered.wait(2)
            for t in range(100): sink.write({"type": "snapshot", "time": t})
            event = {"type": "maneuver_event", "node": {"id": "original"}}
            sink.write(event); event["node"]["id"] = "mutated"
            for t in range(100, 200): sink.write({"type": "snapshot", "time": t})
            assert sink.coalesced == 198 and sink.encoded == 0
            release.set()
            with client.makefile("rb") as stream:
                rows = [json.loads(stream.readline()) for _ in range(4)]
            assert [p["type"] for p in rows] == ["hold", "snapshot", "maneuver_event", "snapshot"]
            assert [rows[1]["time"], rows[3]["time"]] == [99, 199]
            assert rows[2]["node"]["id"] == "original"
        finally:
            release.set(); sink.close(); client.close()
        assert not sink.thread.is_alive()


def test_slow_tcp_does_not_block_producer_and_reconnect_requires_boundary_baseline():
    with listener() as server:
        sink = TCPSink(*server.getsockname(), display=True, timeout=.15)
        client, _ = server.accept()
        sink._socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        try:
            sink.write_future(b"x"*(2*1024*1024), SimpleNamespace())
            started = time.monotonic()
            for t in range(1000): sink.write({"type": "snapshot", "time": t})
            assert time.monotonic()-started < .5
            deadline = time.monotonic()+3
            while not sink.failures and time.monotonic() < deadline: time.sleep(.01)
            assert sink.failures and sink.peak_bytes <= sink.max_bytes
            replacement, _ = server.accept()
            replacement.settimeout(3)
            sink.set_baseline(lambda: [{"type": "create_bodies", "metadata_revision": 2, "event_sequence": 7},
                                       {"type": "snapshot", "time": 1000}])
            deadline = time.monotonic()+2
            while sink._socket is None and time.monotonic() < deadline: time.sleep(.01)
            sink.pop_commands()
            with replacement.makefile("rb") as stream:
                assert json.loads(stream.readline())["event_sequence"] == 7
                assert json.loads(stream.readline())["time"] == 1000
                replacement.sendall(b'{"command":"maneuver.status"}\n')
                commands = []
                deadline = time.monotonic()+2
                while not commands and time.monotonic() < deadline:
                    commands = sink.pop_commands(); time.sleep(.01)
                assert commands == [{"command": "maneuver.status"}]
            replacement.close()
        finally:
            sink.close(); client.close()
        assert not sink.thread.is_alive()


def test_reliable_overflow_is_explicit_and_never_coalesces():
    with listener() as server:
        sink = TCPSink(*server.getsockname(), max_bytes=1024)
        client, _ = server.accept()
        try:
            sink.write({"type": "snapshot", "data": "x"*2048})
            assert sink.failures and sink.coalesced == 0
            with pytest.raises(RuntimeError): sink.write({"type": "snapshot"})
        finally:
            sink.close(); client.close()


def collect(service, request_id, timeout=30):
    packets = []
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        for packet in service.poll():
            if packet.get("request_id") == request_id:
                packets.append(packet)
                if not packet.get("progress"):
                    return packets
        time.sleep(.005)
    pytest.fail("prediction did not finish")


def test_service_wire_chunks_reassemble_to_the_single_legacy_terminal():
    runtime = flight()
    service = ManeuverService(lambda: runtime, end_time=10000)
    base = {"command": "maneuver.preview", "stream_instance_id": service.instance_id, "body_id": "ship",
            "plan": definition(), "effective_time_s": 10, "horizon_s": 4000, "samples": 8192}
    try:
        assert service.handle({**base, "request_id": "legacy"}, 0)["queued"]
        [legacy] = collect(service, "legacy")
        assert legacy["ok"] and "trajectory" not in legacy and legacy["preview_token"]
        assert service.handle({**base, "request_id": "chunked", "progress_protocol": SCHEMA}, 0)["queued"]
        *chunks, final = collect(service, "chunked")
        assert len(chunks) >= 2 and all(p["progress"] and "preview_token" not in p for p in chunks)
        times, track, velocity = [], [], []
        for sequence, packet in enumerate(chunks):
            descriptor = packet["trajectory"]
            assert (descriptor["kind"], descriptor["sequence"], descriptor["start_index"]) == ("chunk", sequence, len(times))
            assert descriptor["coverage"] == [packet["preview"]["times_s"][0], packet["preview"]["times_s"][-1]]
            times += packet["preview"]["times_s"]
            track += packet["preview"]["tracks_m"]["ship"]
            velocity += packet["preview"]["velocities_m_s"]["ship"]
        descriptor = final["trajectory"]
        assert descriptor["kind"] == "final" and descriptor["sequence"] == len(chunks)
        assert descriptor["total_points"] == len(times) and descriptor["coverage"] == [times[0], times[-1]]
        assert "tracks_m" not in final["preview"] and final["preview"]["complete"] and final["preview_token"]
        assert times == legacy["preview"]["times_s"]
        assert track == legacy["preview"]["tracks_m"]["ship"]
        assert velocity == legacy["preview"]["velocities_m_s"]["ship"]
        assert final["preview"]["final_states"] == legacy["preview"]["final_states"]
        # Each wire frame stays well below one complete prediction.
        assert max(len(json.dumps(p)) for p in (*chunks, final)) < .75*len(json.dumps(legacy))
        # A replayed request is a complete baseline, never a partial generation.
        replay = service.handle({**base, "request_id": "chunked", "progress_protocol": SCHEMA}, 0)
        assert "trajectory" not in replay and replay["preview"]["tracks_m"]["ship"] == track
    finally:
        service.close(wait=True)


class StubJob:
    """A worker lease whose one progress message spans many wire chunks."""

    def __init__(self, rows):
        self.request = {"snapshot_id": "snapshot", "purpose": "confirm"}
        self.wire_count = self.wire_sequence = 0
        self.closed = False
        self.message = {"ok": True, "progress": True, "preview": {
            "times_s": [float(i) for i in range(rows)], "start_index": 0, "complete": False,
            "_trajectory": (("ship",), ("ship",), np.zeros((rows, 1, 6)))}}

    def poll(self):
        message, self.message = self.message, None
        return message

    def close(self):
        self.closed = True


@pytest.mark.parametrize("interrupt", ["cancel", "context"])
def test_cancel_or_context_change_closes_an_active_wire_generation(interrupt):
    runtime = flight()
    service = ManeuverService(lambda: runtime, end_time=1000)
    command = {"command": "maneuver.preview", "request_id": "preview", "body_id": "ship", "progress_protocol": SCHEMA}
    job = StubJob(30000)
    service.pending = (job, command, service.context_revision)
    first = [p for p in service.poll() if p.get("request_id") == "preview"]
    assert len(first) == 4 and all(p["progress"] for p in first) and service.delivery is not None
    if interrupt == "cancel":
        assert service.handle({"command": "maneuver.cancel_preview", "request_id": "cancel", "body_id": "ship",
                               "stream_instance_id": service.instance_id, "prediction_request_id": "preview"}, 0)["cancelled"]
    else:
        service.invalidate()
    [terminal] = [p for p in service.poll() if p.get("request_id") == "preview"]
    assert not terminal["ok"] and "trajectory" not in terminal
    assert terminal["code"] == ("preview_superseded" if interrupt == "cancel" else "stale_preview")
    assert job.closed and service.delivery is None and service.pending is None
    # No late fragment of the closed generation reaches the wire.
    assert not [p for p in service.poll() if p.get("request_id") == "preview"]
    assert service.results["preview"][1]["code"] == terminal["code"]


def test_waiting_prediction_start_failure_is_a_result_not_a_streamer_crash():
    runtime = flight()
    service = ManeuverService(lambda: runtime, end_time=1000)
    command = {"command": "maneuver.preview", "request_id": "waiting", "body_id": "ship"}
    def refuse(*args):
        raise ValueError("Prediction snapshot exceeds byte budget")
    service._start_prediction = refuse
    service.waiting_preview = (None, {}, command, service.context_revision)
    [packet] = [p for p in service.poll() if p.get("request_id") == "waiting"]
    assert not packet["ok"] and packet["code"] == "prediction_failed" and "byte budget" in packet["error"]
    assert service.results["waiting"][1] == packet and service.waiting_preview is None


def test_reliable_close_drains_the_queue_and_unsupported_values_fail_explicitly():
    with listener() as server:
        sink = TCPSink(*server.getsockname())
        client, _ = server.accept()
        rows = []
        def read():
            with client.makefile("rb") as stream:
                rows.extend(json.loads(line) for line in stream)
        reader = threading.Thread(target=read)
        reader.start()
        try:
            for t in range(200):
                sink.write({"type": "snapshot", "time": t, "pad": "x"*8192})
            sink.write({"type": "end"})
            sink.close()
            reader.join(5)
            assert len(rows) == 201 and rows[-1]["type"] == "end"
            assert [row["time"] for row in rows[:-1]] == list(range(200)) and sink.coalesced == 0
        finally:
            client.close()
    with listener() as server:
        sink = TCPSink(*server.getsockname())
        client, _ = server.accept()
        try:
            sink.write({"type": "snapshot", "value": {1, 2}})
            assert sink.failures == 1
            with pytest.raises(RuntimeError):
                sink.write({"type": "snapshot"})
        finally:
            sink.close(); client.close()


def test_feed_announces_one_delivery_session_and_rejects_telemetry_without_its_baseline(capsys):
    seen = []
    probe, listener = socket.socketpair()
    with probe, listener:
        probe.shutdown(socket.SHUT_WR)
        _read_jsonl_socket(listener, seen.append)
    assert "producer baseline received" not in capsys.readouterr().out
    lines = [{"type": "create_bodies", "metadata_revision": 1, "stream_instance_id": "s", "bodies": []},
             {"type": "snapshot", "metadata_revision": 1, "time": 1, "bodies": []},
             {"type": "create_bodies", "metadata_revision": 2, "stream_instance_id": "s", "bodies": []},
             {"type": "snapshot", "metadata_revision": 2, "time": 2, "bodies": []},
             {"type": "snapshot", "metadata_revision": 1, "time": 3, "bodies": []}]
    left, right = socket.socketpair()
    with left, right:
        left.sendall(b"".join(json.dumps(line).encode()+b"\n" for line in lines))
        left.shutdown(socket.SHUT_WR)
        with pytest.raises(ValueError, match="baseline"):
            _read_jsonl_socket(right, seen.append)
    assert [p for p in seen if p["type"] == "stream_delivery"] == [
        {"type": "stream_delivery", "connected": True, "stream_instance_id": "s"}]
    assert [p["t"] for p in seen if p["type"] == "state"] == [1, 2]
    assert capsys.readouterr().out.count("producer baseline received") == 1
