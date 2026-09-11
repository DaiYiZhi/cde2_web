"""Real TCP streamer acceptance for native paused and scheduled maneuvers."""
from __future__ import annotations
import json
import os
import queue
import socket
import struct
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
from cde2.dashboard.feed import StreamCommandChannel, dispatch_packet

ROOT = Path(__file__).resolve().parents[2]


def plan(frame, revision=1):
    return {"schema": "cde2.maneuver-plan.v1", "id": "tcp-plan", "revision": revision, "name": "TCP burn",
            "body_id": "ship", "scene_frame": frame, "segments": [
                {"id": "burn-node", "kind": "burn", "start_s": 0, "duration_s": 20, "isp_s": 300,
                 "direction": {"mode": "frame", "frame": "RTN", "reference_body_id": "earth", "vector": [0, 1, 0]},
                 "thrust_curve": [{"t_s": 0, "thrust_n": 100}, {"t_s": 20, "thrust_n": 100}]}]}


@contextmanager
def streamer(tmp_path, backend, *, command_channel=None, broadcast=None, input_path=None):
    input_path = input_path or ROOT / "examples/inputs/maneuver_earth_orbit.json"
    if backend == "rails":
        input_path = tmp_path / "earth.trk"
        header = {"frame_count": 2, "body_count": 1, "sample_dt_seconds": 10000, "duration_seconds": 10000,
                  "frame": "Earth-centered demonstration inertial",
                  "units": {"position": "m", "velocity": "m/s", "mass": "kg", "time": "s"},
                  "bodies": [{"body_id": "earth", "mass_kg": 5.972168e24, "radius": 6371000, "group": "planet"}]}
        encoded = json.dumps(header).encode()
        input_path.write_bytes(b"CDE2TRK1" + struct.pack("<I", len(encoded)) + encoded + struct.pack("<12d", *([0.0]*12)))
    packets = queue.Queue()
    with socket.socket() as server, (tmp_path / "stderr.log").open("w+") as stderr:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.settimeout(20)
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), CDE2_DATA_ROOT=str(tmp_path / "data"))
        args = [sys.executable, "-m", f"cde2.streams.{backend}", "--input", str(input_path),
                "--mode", "tcp", "--host", "127.0.0.1", "--port", str(server.getsockname()[1]),
                "--t-end", "10000", "--dt-out", ".1", "--realtime", "--future-horizon", "0"]
        if backend == "rebound":
            args.append("--include-static-source")
        process = subprocess.Popen(args, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=stderr)
        connection = None
        channel = command_channel or StreamCommandChannel()
        try:
            connection, _ = server.accept()
            channel.attach(connection)
            def reader():
                try:
                    with connection.makefile("rb") as stream:
                        for line in stream:
                            packet = json.loads(line)
                            if broadcast is not None:
                                dispatch_packet(packet, broadcast)
                            packets.put(packet)
                except (OSError, ValueError):
                    pass
            thread = threading.Thread(target=reader, daemon=True)
            thread.start()
            def send(command, **fields):
                assert channel.send({"type": "command", "target": "streamer", "command": command, **fields})
            def receive(predicate, timeout=25):
                deadline = time.monotonic()+timeout
                while time.monotonic() < deadline:
                    try:
                        packet = packets.get(timeout=.1)
                        if predicate(packet):
                            return packet
                    except queue.Empty:
                        if process.poll() is not None:
                            break
                stderr.flush()
                pytest.fail(f"Streamer response timed out (exit={process.poll()}): " + (tmp_path/"stderr.log").read_text())
            yield send, receive, process
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)
            if connection is not None:
                channel.detach(connection)
                connection.close()


@pytest.mark.parametrize("backend", ["rebound", "rails"])
def test_preview_commit_updates_authoritative_stream_while_paused(tmp_path, backend):
    with streamer(tmp_path, backend) as (send, receive, process):
        initial = receive(lambda p: p["type"] == "create_bodies")
        assert initial["maneuver_capabilities"]["enabled"]
        instance = initial["stream_instance_id"]
        send("runtime_timing", paused=True)
        assert receive(lambda p: p["type"] == "runtime_timing" and p.get("paused"))["ok"]
        if backend == "rails":
            send("add_body", body_id="ship", group="ship", x=7000000, y=0, z=0, vx=0, vy=7546.053, vz=0)
            created = receive(lambda p: p["type"] == "create_bodies" and "ship" in p["maneuver_capabilities"]["target_ids"])
            assert created["stream_instance_id"] == instance
        def command(name, **fields):
            request_id = uuid.uuid4().hex
            send(name, request_id=request_id, stream_instance_id=instance, body_id="ship", **fields)
            return receive(lambda p: p.get("request_id") == request_id and not p.get("queued"))
        state = command("maneuver.status")["state"]
        now = state["time_s"]
        raw = plan(initial["maneuver_capabilities"]["scene_frame"])
        coast = command("maneuver.reference", plan=None, reference_body_id="earth", view_reference_body_id="earth",
                        effective_time_s=now, horizon_s=60, samples=31)
        assert coast["ok"], coast
        assert "preview_token" not in coast
        reference = command("maneuver.reference", plan=raw, before_segment_id="burn-node", reference_body_id="earth",
                            view_reference_body_id="earth", effective_time_s=now, horizon_s=60, samples=31)
        assert reference["ok"], reference
        assert "preview_token" not in reference
        assert reference["reference"]["before_segment_id"] == "burn-node"
        assert reference["reference"]["view_reference_body_id"] == "earth"
        assert reference["reference"]["times_s"] == coast["reference"]["times_s"]
        for body_id, positions in reference["reference"]["tracks_m"].items():
            for actual, expected in zip(positions, coast["reference"]["tracks_m"][body_id], strict=True):
                assert actual == pytest.approx(expected, rel=0, abs=1e-7)
        assert set(reference["reference"]["velocities_m_s"]) == {"ship", "earth"}
        assert command("maneuver.status")["state"]["crafts"] == state["crafts"]
        result = command("maneuver.preview", plan=raw, effective_time_s=now, horizon_s=60, samples=31,
                         reference_body_id="earth", view_reference_body_id="earth")
        assert result["ok"], result
        assert result["preview"]["nodes"][0]["node_id"] == "burn-node"
        assert set(result["preview"]["velocities_m_s"]) == {"ship", "earth"}
        assert "earth" in result["preview"]["nodes"][0]["reference_states"]
        final = result["preview"]["final_states"]["ship"]
        confirmed = command("maneuver.commit", preview_token=result["preview_token"])
        assert confirmed["ok"], confirmed
        send("runtime_seek", target_time=now+60, pause_after=True)
        snapshot = receive(lambda p: p["type"] == "snapshot" and p["time"] >= now+60)
        ship = next(b for b in snapshot["bodies"] if b["body_id"] == "ship")
        assert ship["position"] == pytest.approx(final[0], abs=.1)
        assert ship["linear_velocity"] == pytest.approx(final[1], abs=1e-4)
        state = command("maneuver.status")["state"]
        craft = next(c for c in state["crafts"] if c["body_id"] == "ship")
        assert craft["status"] == "completed"
        assert craft["fuel_mass_kg"] == pytest.approx(100-2000/(300*9.80665), abs=1e-8)
        assert process.poll() is None


@pytest.mark.parametrize("backend", ["rebound", "rails"])
def test_running_revision_keeps_old_thrust_until_confirmed_future_boundary(tmp_path, backend):
    with streamer(tmp_path, backend) as (send, receive, process):
        initial = receive(lambda p: p["type"] == "create_bodies")
        instance = initial["stream_instance_id"]
        send("runtime_timing", paused=True)
        receive(lambda p: p["type"] == "runtime_timing" and p.get("paused"))
        if backend == "rails":
            send("add_body", body_id="ship", group="ship", x=7000000, y=0, z=0, vx=0, vy=7546.053, vz=0)
            receive(lambda p: p["type"] == "create_bodies" and "ship" in p["maneuver_capabilities"]["target_ids"])

        def command(name, **fields):
            request_id = uuid.uuid4().hex
            send(name, request_id=request_id, stream_instance_id=instance, body_id="ship", **fields)
            return receive(lambda p: p.get("request_id") == request_id and not p.get("queued"))

        now = command("maneuver.status")["state"]["time_s"]
        start = now + 60
        raw = plan(initial["maneuver_capabilities"]["scene_frame"])
        raw["segments"][0].update(duration_s=300, thrust_curve=[{"t_s": 0, "thrust_n": 100}, {"t_s": 300, "thrust_n": 100}])
        send("runtime_timing", paused=False)
        receive(lambda p: p["type"] == "runtime_timing" and p.get("paused") is False)
        preview = command("maneuver.preview", plan=raw, effective_time_s=start, horizon_s=400, samples=50)
        assert preview["ok"], preview
        confirmed = command("maneuver.commit", preview_token=preview["preview_token"])
        assert confirmed["ok"], confirmed
        assert confirmed["state"]["crafts"][0]["status"] == "scheduled"
        send("runtime_seek", target_time=start+10, pause_after=False)
        receive(lambda p: p["type"] == "snapshot" and p["time"] >= start+10)
        state = command("maneuver.status")["state"]
        assert state["crafts"][0]["status"] == "running"
        effective = state["time_s"]+120
        revised = plan(raw["scene_frame"], revision=2)
        revised["segments"][0].update(duration_s=10, thrust_curve=[{"t_s": 0, "thrust_n": 200}, {"t_s": 10, "thrust_n": 200}])
        preview = command("maneuver.preview", plan=revised, effective_time_s=effective, replace_active=True, horizon_s=200, samples=50)
        assert preview["ok"], preview
        still_old = command("maneuver.status")["state"]["crafts"][0]
        assert still_old["plan"]["revision"] == 1 and still_old["thrust_n"] == 100
        confirmed = command("maneuver.update", preview_token=preview["preview_token"])
        assert confirmed["ok"], confirmed
        assert confirmed["state"]["crafts"][0]["pending_revision"] == 2
        assert confirmed["state"]["crafts"][0]["thrust_n"] == 100
        send("runtime_seek", target_time=effective+20, pause_after=True)
        receive(lambda p: p["type"] == "snapshot" and p["time"] >= effective+20)
        craft = command("maneuver.status")["state"]["crafts"][0]
        assert craft["status"] == "completed" and craft["plan"]["revision"] == 2
        assert craft["fuel_mass_kg"] == pytest.approx(100-(100*(effective-start)+2000)/(300*9.80665), abs=1e-7)
        assert process.poll() is None


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
