"""Contact acceptance through the same command channel used by the Dashboard."""
import json
import math
import subprocess
import time
import uuid

import pytest

from cde2.runtime.timing import send_control_command
from tests.integration.test_maneuver_runtime import streamer
from tests.native.test_e2e_tcp import collision_begin_events, consumer_path, unused_loopback_port


@pytest.mark.parametrize("commit,fps,disconnect,jolt_dt", [
    (False, 4, False, .25), (True, 4, False, .25), (True, 1, True, .25), (True, 1, True, .75),
])
def test_spawned_ship_contacts_only_after_confirmed_maneuver(tmp_path, commit, fps, disconnect, jolt_dt):
    # The ship passes 2 m off the target on its original course. A 1 m/s
    # lateral impulse puts it within the 0.6 m contact radius only at t=12
    # on the quarter-second grid, and entirely between samples on the .75 s grid.
    # The second starting body crosses the target during the seek to t=10.
    scene = tmp_path / "scene.json"
    scene.write_text(json.dumps({
        "schema": "cde2.physical-scene.v1", "frame": "simulation_inertial", "G": 0,
        "units": {"position": "cm", "velocity": "cm/s", "mass": "kg", "time": "s"},
        "bodies": [{"body_id": "target", "position": [825, 0, 0], "velocity": [0, 0, 0],
                    "radius": 30, "mass_kg": 0},
                   {"body_id": "seek-probe", "position": [-2000, 0, 0], "velocity": [600, 0, 0],
                    "radius": 30, "mass_kg": 0}],
    }))
    port = unused_loopback_port()
    log = tmp_path / "jolt.log"
    with log.open("w") as output:
        jolt = subprocess.Popen([str(consumer_path()), "--port", str(port), "--threads", "1"],
                                stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 10
            while "Waiting for stream on" not in log.read_text():
                assert jolt.poll() is None and time.monotonic() < deadline, log.read_text()
                time.sleep(.02)
            control = unused_loopback_port()
            with streamer(tmp_path, "rebound", input_path=scene, delivery="display", extra_args=(
                    "--jolt-port", str(port), "--jolt-dt", str(jolt_dt), "--control-port", str(control),
                    "--position-scale", "2", "--radius-scale", "3", "--t-end", "13",
            )) as (send, receive, process):
                instance = receive(lambda p: p["type"] == "create_bodies")["stream_instance_id"]
                send("runtime_seek", target_time=10, pause_after=True)
                receive(lambda p: p["type"] == "runtime_seek" and p.get("ok") and p.get("paused"))
                send("add_body", body_id="ship", group="ship", frame_mode="inertial", y=400, vx=800, radius=90)
                receive(lambda p: p["type"] == "create_bodies" and "ship" in p["maneuver_capabilities"]["target_ids"])

                def command(name, **fields):
                    key = uuid.uuid4().hex
                    send(name, request_id=key, stream_instance_id=instance, body_id="ship", **fields)
                    return receive(lambda p: p.get("request_id") == key and not p.get("queued") and not p.get("progress"))

                plan = {"schema": "cde2.maneuver-plan.v1", "id": "crossing", "revision": 1,
                        "body_id": "ship", "scene_frame": "simulation_inertial", "segments": [
                            {"id": "turn", "kind": "impulse", "start_s": 0, "duration_s": 0,
                             "isp_s": 300, "delta_v_m_s": 1, "direction": {"mode": "vector", "vector": [0, -1, 0]}}]}
                preview = command("maneuver.preview", plan=plan, effective_time_s=10, horizon_s=3, samples=4)
                assert preview["ok"], preview
                if commit:
                    assert command("maneuver.commit", preview_token=preview["preview_token"])["ok"]
                if disconnect:
                    send.disconnect()
                timing = send_control_command("127.0.0.1", control, {
                    "type": "command", "command": "runtime_timing", "time_scale": 12,
                    "output_fps": fps, "output_scope": "display", "paused": False})
                assert timing["ok"]
                assert process.wait(timeout=12) == 0, (tmp_path / "stderr.log").read_text()
            assert jolt.wait(timeout=5) == 0, log.read_text()
        finally:
            if jolt.poll() is None:
                jolt.kill()
                jolt.wait(timeout=5)
    transcript = log.read_text()
    assert "Live collision stream ready." in transcript and "End frame received at t=13" in transcript
    events = collision_begin_events(transcript)
    assert [(e["body_a"]["body_id"], e["body_b"]["body_id"], e["simulation_time_s"]) for e in events] == (
        [("target", "ship", 12 if jolt_dt == .25 else 12.25)] if commit else [])
    if commit:
        # |(4u - 8.25, 2 - u)| = 0.6 for u seconds after the impulse.
        first_contact = 10 + (70 - math.sqrt(70**2 - 68 * (8.25**2 + 4 - .6**2))) / 34
        assert events[0]["contact_time_s"] == pytest.approx(first_contact, abs=1e-6)
