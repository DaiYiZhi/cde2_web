"""New maneuver envelopes remain correlated across Dashboard transport."""
import json
import socket
from cde2.dashboard.feed import StreamCommandChannel, dispatch_packet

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

if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
