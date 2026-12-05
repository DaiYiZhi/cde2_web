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
def streamer(tmp_path, backend, *, command_channel=None, broadcast=None, input_path=None, rail_body_count=1,
             delivery="reliable", grouped=False, extra_args=()):
    input_path = input_path or ROOT / "examples/inputs/maneuver_earth_orbit.json"
    if backend in ("rails", "hermite"):
        input_path = tmp_path / "earth.trk"
        header = {"frame_count": 2, "body_count": rail_body_count, "sample_dt_seconds": 10000, "duration_seconds": 10000,
                  "frame": "Earth-centered demonstration inertial",
                  "units": {"position": "m", "velocity": "m/s", "mass": "kg", "time": "s"},
                  "bodies": [{"body_id": "earth", "mass_kg": 5.972168e24, "radius": 6371000, "group": "planet"}]}
        states = [0.0] * 6
        for index in range(1, rail_body_count):
            header["bodies"].append({"body_id": f"source_{index}", "mass_kg": 1e22, "radius": 1e5, "group": "planet"})
            states.extend([1e9 * index, 2e8 * index, 0, 0, 0, 0])
        if backend == "hermite":
            header.update(schema="cde2.trajectory_rails.v2", version=2, interpolation="hermite-v1",
                          t_start_seconds=0., t_end_seconds=10000., epoch="2026-05-21 UTC",
                          et_start_seconds_tdb=832593669.1851524, observer="SSB", abcorr="NONE",
                          source={"test": "stationary Earth"})
        encoded = json.dumps(header).encode()
        input_path.write_bytes((b"CDE2TRK2" if backend == "hermite" else b"CDE2TRK1") + struct.pack("<I", len(encoded)) + encoded
                               + struct.pack(f"<{len(states) * 2}d", *(states * 2)))
    packets = queue.Queue()
    with socket.socket() as server, (tmp_path / "stderr.log").open("w+") as stderr:
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.settimeout(20)
        env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), CDE2_DATA_ROOT=str(tmp_path / "data"))
        args = [sys.executable, "-m", f"cde2.streams.{'rails' if backend == 'hermite' else backend}", "--input", str(input_path),
                "--mode", "tcp", "--host", "127.0.0.1", "--port", str(server.getsockname()[1]),
                "--t-end", "10000", "--dt-out", ".1", "--realtime", "--future-horizon", "0"]
        args += ["--tcp-delivery", delivery]
        if grouped:
            args += ["--rail-grouping", "rail-dependencies-v1", "--rail-group-workers", "4"]
        if backend == "rebound":
            args.append("--include-static-source")
        args.extend(extra_args)
        process = subprocess.Popen(args, cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=stderr)
        connection = None
        channel = command_channel or StreamCommandChannel()
        try:
            connection, _ = server.accept()
            channel.attach(connection)
            def reader(peer):
                try:
                    with peer.makefile("rb") as stream:
                        for line in stream:
                            packet = json.loads(line)
                            if broadcast is not None:
                                dispatch_packet(packet, broadcast)
                            packets.put(packet)
                except (OSError, ValueError):
                    pass
            thread = threading.Thread(target=reader, args=(connection,), daemon=True)
            thread.start()
            def send(command, **fields):
                assert channel.send({"type": "command", "target": "streamer", "command": command, **fields})
            def disconnect():
                nonlocal connection
                server.close()
                channel.detach(connection)
                connection.shutdown(socket.SHUT_RDWR)
                connection.close()
                connection = None
                thread.join(timeout=2)
            send.disconnect = disconnect
            def reconnect():
                nonlocal connection, thread
                channel.detach(connection)
                connection.close()
                thread.join(timeout=2)
                while not packets.empty():
                    packets.get_nowait()
                connection, _ = server.accept()
                channel.attach(connection)
                thread = threading.Thread(target=reader, args=(connection,), daemon=True)
                thread.start()
            send.reconnect = reconnect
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


@pytest.mark.parametrize("backend", ["rebound", "rails", "hermite"])
def test_display_reconnect_continues_physics_and_recovers_lost_command_result(tmp_path, backend):
    class ReconnectingChannel(StreamCommandChannel):
        pass
    # Use the production sink and a listener that deliberately replaces its TCP
    # peer. The ordinary fixture creates a verified small Rail when requested.
    channel = ReconnectingChannel()
    with streamer(tmp_path, backend, command_channel=channel, delivery="display") as (send, receive, process):
        initial = receive(lambda p: p["type"] == "create_bodies")
        instance = initial["stream_instance_id"]
        send("runtime_timing", paused=True)
        receive(lambda p: p["type"] == "runtime_timing" and p.get("paused"))
        if backend in ("rails", "hermite"):
            send("add_body", body_id="ship", group="ship", x=7000000, vy=7546.053)
            receive(lambda p: p["type"] == "create_bodies" and "ship" in p["maneuver_capabilities"]["target_ids"])
        send("maneuver.status", request_id="subscribe-status", state_protocol="cde2.maneuver-state-delta.v1")
        subscribed = receive(lambda p: p["type"] == "maneuver_state" and "state_revision" in p)
        assert subscribed["stream_instance_id"] == instance
        send("maneuver.abort", request_id="lost-response", body_id="ship", stream_instance_id=instance)
        original = receive(lambda p: p.get("request_id") == "lost-response")
        # The browser is assumed to have lost this response; only a query, never
        # a resubmission of the flight command, is used to recover it.
        send("runtime_timing", paused=False)
        receive(lambda p: p["type"] == "runtime_timing" and not p.get("paused"))
        before = receive(lambda p: p["type"] == "snapshot")["time"]
        # Drop the consumer and assert the independent runtime control endpoint
        # is not needed to keep the process alive and integrating.
        sock = channel._sock
        sock.shutdown(socket.SHUT_RDWR)
        time.sleep(.4)
        assert process.poll() is None
        send.reconnect()
        # The kernel completes the reconnect before accept(), so the baseline
        # is cut at the disconnect; nothing queued for the old peer precedes it.
        baseline = receive(lambda p: True)
        assert baseline["type"] == "create_bodies"
        assert baseline["stream_instance_id"] == instance and "event_sequence" in baseline
        first = receive(lambda p: p["type"] == "snapshot")
        assert first["time"] >= before and first["metadata_revision"] == baseline["metadata_revision"]
        recovered = receive(lambda p: p["type"] == "maneuver_state")
        assert "state_revision" not in recovered
        assert [c["body_id"] for c in recovered["crafts"]] == [c["body_id"] for c in subscribed["crafts"]]
        send("maneuver.status", request_id="subscribe-again", state_protocol="cde2.maneuver-state-delta.v1")
        renewed = receive(lambda p: p["type"] == "maneuver_state" and "state_revision" in p)
        assert renewed["state_revision"] > subscribed["state_revision"]
        # Integration continues past the disconnect at 1x realtime.
        after = receive(lambda p: p["type"] == "snapshot" and p["time"] >= before+.3)
        assert after["metadata_revision"] == baseline["metadata_revision"]
        send("maneuver.result", request_id="recover", target_request_id="lost-response", stream_instance_id=instance)
        recovered = receive(lambda p: p.get("request_id") == "recover")
        assert recovered["result"] == original
        assert recovered["state"]["context_revision"] == original["context_revision"]
        send("maneuver.result", request_id="expired", target_request_id="outside-window", stream_instance_id=instance)
        assert receive(lambda p: p.get("request_id") == "expired")["delivery_status"] == "resync_required"


@pytest.mark.parametrize("backend", ["rebound", "rails"])
def test_paused_display_publishes_visual_edit_without_advancing_physics(tmp_path, backend):
    with streamer(tmp_path, backend, delivery="display") as (send, receive, _process):
        initial = receive(lambda p: p["type"] == "create_bodies")
        send("runtime_timing", paused=True)
        receive(lambda p: p["type"] == "runtime_timing" and p.get("paused"))
        earth = next(b for b in initial["bodies"] if b["body_id"] == "earth")
        send("set_visual", body_id="earth", request_id="edit-earth",
             visual={"geometry": "box", "icon_size_px": 24, "geometry_color": "#26B873", "orbit_color": "#EF20A9"})
        edit = receive(lambda p: p.get("request_id") == "edit-earth", timeout=4)
        assert edit["type"] == "body_visuals" and edit["ok"]
        assert edit["bodies"][0]["idx"] == earth["source_index"]
        assert edit["bodies"][0]["visual"]["orbit_color"] == "#ef20a9"
        assert edit["bodies"][0]["visual"]["geometry_color"] == "#26b873"
        assert edit["bodies"][0]["visual"]["icon_size_px"] == 24
        send("set_visual", body_id="missing", idx=earth["source_index"], request_id="missing", visual={})
        assert not receive(lambda p: p.get("request_id") == "missing")["ok"]
        send("add_body", body_id="survey", display_name="scout", group="ship", x=7100000, vy=7400, radius=3,
             visual={"icon_size_px": 18, "geometry_color": "#01AB3C", "orbit_color": "#234567"})
        catalog = receive(lambda p: p["type"] == "create_bodies" and any(b["body_id"] == "survey" for b in p["bodies"]))
        catalog_bodies = {b["body_id"]: b for b in catalog["bodies"]}
        assert catalog_bodies["earth"]["visual"] == edit["bodies"][0]["visual"]
        assert catalog_bodies["earth"]["shape"] == earth["shape"]
        assert catalog_bodies["survey"]["visual"]["icon_size_px"] == 18
        assert catalog_bodies["survey"]["visual"]["orbit_color"] == "#234567"
        assert catalog_bodies["survey"]["visual"]["geometry_color"] == "#01ab3c"
        assert catalog_bodies["survey"]["shape"]["radius"] == 3
        send("add_body", body_id="scout", group="ship", x=7300000, vy=7300)
        catalog = receive(lambda p: p["type"] == "create_bodies" and any(b["body_id"] == "scout" for b in p["bodies"]))
        send("set_visual", body_id="earth", request_id="reset", visual={"geometry": "sphere"})
        reset = receive(lambda p: p.get("request_id") == "reset")["bodies"][0]["visual"]
        assert not {"icon_size_px", "orbit_color", "geometry_color"}.intersection(reset)
        send("runtime_timing", paused=False)
        snapshot = receive(lambda p: p["type"] == "snapshot")
        assert snapshot["metadata_revision"] == catalog["metadata_revision"]
        send("set_visual", body_id="scout", request_id="running", visual={"geometry_color": "invalid", "orbit_color": "#123456"})
        live = receive(lambda p: p.get("request_id") == "running")
        assert live["bodies"][0]["body_id"] == "scout"
        assert live["bodies"][0]["visual"]["orbit_color"] == "#123456"
        assert "geometry_color" not in live["bodies"][0]["visual"]


def add_rail_test_ships(send, receive, grouped):
    send("add_body", body_id="ship", group="ship", x=7000000, vy=7546.053)
    expected = {"ship"}
    if grouped:
        for index in (1, 2):
            body_id = f"coast_{index}"
            send("add_body", body_id=body_id, group="ship", x=8000000 + index * 1000, vy=7058.686)
            expected.add(body_id)
    return receive(lambda p: p["type"] == "create_bodies"
                   and expected.issubset(p["maneuver_capabilities"]["target_ids"]))


@pytest.mark.parametrize("backend,grouped", [("rebound", False), ("rails", False), ("hermite", False),
                                            ("rails", True), ("hermite", True)])
def test_preview_commit_updates_authoritative_stream_while_paused(tmp_path, backend, grouped):
    with streamer(tmp_path, backend, grouped=grouped) as (send, receive, process):
        initial = receive(lambda p: p["type"] == "create_bodies")
        assert initial["maneuver_capabilities"]["enabled"]
        instance = initial["stream_instance_id"]
        send("runtime_timing", paused=True)
        assert receive(lambda p: p["type"] == "runtime_timing" and p.get("paused"))["ok"]
        if backend in ("rails", "hermite"):
            created = add_rail_test_ships(send, receive, grouped)
            assert created["stream_instance_id"] == instance
        def command(name, **fields):
            request_id = uuid.uuid4().hex
            send(name, request_id=request_id, stream_instance_id=instance, body_id="ship", **fields)
            return receive(lambda p: p.get("request_id") == request_id and not p.get("queued") and not p.get("progress"))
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


@pytest.mark.parametrize("backend,grouped", [("rebound", False), ("rails", False), ("hermite", False),
                                            ("rails", True), ("hermite", True)])
def test_running_revision_keeps_old_thrust_until_confirmed_future_boundary(tmp_path, backend, grouped):
    with streamer(tmp_path, backend, grouped=grouped) as (send, receive, process):
        initial = receive(lambda p: p["type"] == "create_bodies")
        instance = initial["stream_instance_id"]
        send("runtime_timing", paused=True)
        receive(lambda p: p["type"] == "runtime_timing" and p.get("paused"))
        if backend in ("rails", "hermite"):
            add_rail_test_ships(send, receive, grouped)

        def command(name, **fields):
            request_id = uuid.uuid4().hex
            send(name, request_id=request_id, stream_instance_id=instance, body_id="ship", **fields)
            return receive(lambda p: p.get("request_id") == request_id and not p.get("queued") and not p.get("progress"))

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


@pytest.mark.parametrize("backend,rail_body_count", [("rebound", 1), ("rails", 1), ("rails", 32), ("hermite",32)])
def test_interactive_local_prediction_remains_isolated_before_full_confirmation(tmp_path, backend, rail_body_count):
    with streamer(tmp_path, backend, rail_body_count=rail_body_count) as (send, receive, process):
        initial = receive(lambda p: p["type"] == "create_bodies")
        instance = initial["stream_instance_id"]
        send("runtime_timing", paused=True)
        receive(lambda p: p["type"] == "runtime_timing" and p.get("paused"))
        if backend in ("rails", "hermite"):
            send("add_body", body_id="ship", group="ship", x=7000000, y=0, z=0, vx=0, vy=7546.053, vz=0)
            receive(lambda p: p["type"] == "create_bodies" and "ship" in p["maneuver_capabilities"]["target_ids"])

        def command(name, **fields):
            request_id = uuid.uuid4().hex
            send(name, request_id=request_id, stream_instance_id=instance, body_id="ship", **fields)
            return receive(lambda p: p.get("request_id") == request_id and not p.get("queued") and not p.get("progress"))

        before = command("maneuver.status")["state"]
        now = before["time_s"]
        raw = plan(initial["maneuver_capabilities"]["scene_frame"])
        raw["segments"][0].update(start_s=10)
        later = {**raw["segments"][0], "id": "later-burn", "start_s": 5000}
        raw["segments"].append(later)
        local_results = []
        for _ in range(5):
            local = command("maneuver.preview", purpose="interactive", edit_revision=7, selected_node_id="burn-node",
                            plan=raw, effective_time_s=now, horizon_s=6000, samples=256,
                            reference_body_id="earth", view_reference_body_id="earth")
            assert local["ok"], local
            assert "preview_token" not in local
            assert local["edit_revision"] == 7 and local["snapshot_id"]
            preview = local["preview"]
            assert preview["coverage_end_s"] <= now + 310
            assert preview["coverage_end_s"] < now + later["start_s"]
            assert set(preview["tracks_m"]) == {"ship", "earth"}
            assert not any(node["segment_id"] == "later-burn" for node in preview["nodes"])
            assert command("maneuver.status")["state"] == before
            local_results.append(preview)
            # A cold worker can spend its cooperative budget restoring modules
            # before reaching the node. Subsequent input resumes its cached
            # prefix; even this partial response must remain token-free/isolated.
            if any(node["segment_id"] == "burn-node" for node in preview["nodes"]):
                break
        (tmp_path / "interactive-results.json").write_text(json.dumps(local_results))
        assert any(node["segment_id"] == "burn-node" for node in preview["nodes"]), local_results
        if preview["complete"]:
            assert preview["coverage_end_s"] == pytest.approx(now + 310)
        assert not any(node["segment_id"] == "later-burn" for node in preview["nodes"])
        after = command("maneuver.status")["state"]
        assert after["time_s"] == now and after["crafts"] == before["crafts"]
        rejected = command("maneuver.commit", preview_token=local.get("preview_token", ""))
        assert not rejected["ok"] and rejected["code"] == "stale_preview"

        complete = command("maneuver.preview", purpose="confirm", plan=raw, effective_time_s=now,
                           horizon_s=5100, samples=128, reference_body_id="earth", view_reference_body_id="earth")
        assert complete["ok"] and complete["preview_token"], complete
        assert any(node["segment_id"] == "later-burn" for node in complete["preview"]["nodes"])
        expected = complete["preview"]["final_states"]["ship"]
        assert command("maneuver.commit", preview_token=complete["preview_token"])["ok"]
        send("runtime_seek", target_time=now+5100, pause_after=True)
        current = receive(lambda p: p["type"] == "snapshot" and p["time"] >= now+5100)
        ship = next(body for body in current["bodies"] if body["body_id"] == "ship")
        assert ship["position"] == pytest.approx(expected[0], abs=.1)
        assert ship["linear_velocity"] == pytest.approx(expected[1], abs=1e-4)
        craft = command("maneuver.status")["state"]["crafts"][0]
        assert craft["fuel_mass_kg"] == pytest.approx(100-4000/(300*9.80665), abs=1e-7)
        assert process.poll() is None


@pytest.mark.parametrize('backend,grouped', [('hermite', False), ('rails', True), ('hermite', True)])
def test_hermite_tcp_one_hundred_preview_commit_execution_cycles(tmp_path, backend, grouped):
    with streamer(tmp_path,backend,grouped=grouped) as (send,receive,process):
        initial=receive(lambda p:p['type']=='create_bodies')
        send('runtime_timing',paused=True)
        receive(lambda p:p['type']=='runtime_timing' and p.get('paused'))
        add_rail_test_ships(send, receive, grouped)
        def command(name,**fields):
            request_id=uuid.uuid4().hex
            send(name,request_id=request_id,stream_instance_id=initial['stream_instance_id'],body_id='ship',**fields)
            return receive(lambda p:p.get('request_id')==request_id and not p.get('queued') and not p.get('progress'))
        for index in range(100):
            now=command('maneuver.status')['state']['time_s']
            raw=plan(initial['maneuver_capabilities']['scene_frame'],index+1)
            raw['segments'][0].update(duration_s=.5,thrust_curve=[{'t_s':0,'thrust_n':1},{'t_s':.5,'thrust_n':1}])
            preview=command('maneuver.preview',plan=raw,effective_time_s=now,horizon_s=1,samples=3)
            assert preview['ok'],preview
            expected=preview['preview']['final_states']['ship']
            assert command('maneuver.commit',preview_token=preview['preview_token'])['ok']
            send('runtime_seek',target_time=now+1,pause_after=True)
            state=receive(lambda p:p['type']=='snapshot' and p['time']>=now+1)
            ship=next(b for b in state['bodies'] if b['body_id']=='ship')
            assert ship['position']==pytest.approx(expected[0],abs=.1)
            assert ship['linear_velocity']==pytest.approx(expected[1],abs=1e-4)
        craft=command('maneuver.status')['state']['crafts'][0]
        assert craft['status']=='completed' and craft['plan']['revision']==100
        assert craft['fuel_mass_kg']==pytest.approx(100-50/(300*9.80665),abs=1e-8)
        assert process.poll() is None


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
