"""New maneuver envelopes remain correlated across Dashboard transport."""
import json
import socket
import pytest
from cde2.dashboard.feed import StreamCommandChannel, dispatch_packet

@pytest.mark.parametrize("command,plan,before", [
    ("maneuver.reference", None, ""),
    ("maneuver.reference", {"segments": [{"id": "first"}, {"id": "second"}]}, "second"),
    ("maneuver.preview", {"segments": [{"id": "first"}]}, ""),
])
def test_visual_reference_fields_survive_dashboard_transport(command, plan, before):
    left, right = socket.socketpair()
    try:
        right.settimeout(1)
        channel = StreamCommandChannel()
        channel.attach(left)
        request = {"type": "command", "target": "streamer", "command": command,
                   "request_id": "visual-reference", "stream_instance_id": "runtime-1", "body_id": "probe_1",
                   "reference_body_id": "earth", "view_reference_body_id": "sun", "before_segment_id": before,
                   "purpose": "interactive", "edit_revision": 12, "selected_node_id": "second",
                   "selected_segment_id": "second", "work_budget_ms": 100,
                   "plan": plan, "effective_time_s": 12.5, "horizon_s": 3600, "samples": 256}
        assert channel.send(request)
        actual = json.loads(right.recv(8192))
        assert actual == {key: value for key, value in request.items() if key != "target"}
    finally:
        left.close()
        right.close()

def test_stream_command_channel_forwards_native_plan_without_rewriting_si():
    left, right = socket.socketpair()
    try:
        channel = StreamCommandChannel()
        channel.attach(left)
        request = {"type": "command", "target": "streamer", "command": "maneuver.preview",
                   "request_id": "r1", "stream_instance_id": "s1", "body_id": "ship",
                   "plan": {"schema": "cde2.maneuver-plan.v1", "segments": [{"duration_s": 123.25}]},
                   "effective_time_s": 10.5, "replace_active": True, "horizon_s": 600, "samples": 128}
        assert channel.send(request)
        actual = json.loads(right.recv(8192))
        for key in request.keys() - {"target"}:
            assert actual[key] == request[key]
    finally:
        left.close()
        right.close()

def test_dispatch_forwards_authoritative_maneuver_packets():
    seen = []
    packets = [{"type": kind, "request_id": "r1", "stream_instance_id": "s1", "body_id": "ship"}
               for kind in ("maneuver_result", "maneuver_state", "maneuver_event")]
    for packet in packets:
        assert not dispatch_packet(packet, seen.append)
    assert seen == packets


def test_progress_metadata_and_cancel_prediction_survive_transport():
    left, right = socket.socketpair()
    try:
        channel = StreamCommandChannel()
        channel.attach(left)
        request = {"type": "command", "target": "streamer", "command": "maneuver.cancel_preview",
                   "request_id": "cancel-1", "prediction_request_id": "preview-1", "body_id": "ship",
                   "stream_instance_id": "instance-1"}
        assert channel.send(request)
        assert json.loads(right.recv(8192)) == {key: value for key, value in request.items() if key != "target"}
    finally:
        left.close()
        right.close()
    seen = []
    packet = {"type": "maneuver_result", "ok": True, "progress": True, "purpose": "interactive",
              "request_id": "preview-1", "edit_revision": 7, "snapshot_id": "snapshot-1",
              "preview": {"complete": False, "coverage_start_s": 10, "coverage_end_s": 60, "requested_end_s": 310}}
    assert not dispatch_packet(packet, seen.append)
    assert seen == [packet]

if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
