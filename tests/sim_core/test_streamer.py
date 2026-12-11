"""Real native owner, bounded TCP delivery, and the production Dashboard."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import json
import struct
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from uuid import uuid4
import asyncio

import numpy as np
import pytest

from cde2.runtime.future_wire import binary_envelope, binary_payload_length
from cde2.runtime import state_frame
from cde2.runtime.state_frame import KinematicFrame
from cde2.runtime.timing import RuntimeTimingState, send_control_command
from cde2.sim_core import GravitySourceDesc, SimConfig, SimCoreWorld, SpawnDesc, WebDisplayBridge
from cde2.sim_core.session import SimCoreSession, body_id


def port():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return server.getsockname()[1]


@contextmanager
def child(module, *args, env=None):
    proc = subprocess.Popen([sys.executable, "-u", "-m", module, *map(str, args)], env=env)
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            pytest.fail(f"{module} failed to shut down")


def request(name, **fields):
    return {"type": "command", "command": name, "command_id": uuid4().hex, **fields}


def test_adaptive_future_frame_selection_and_independent_times():
    with SimCoreWorld(SimConfig(worker_threads=2)) as world:
        mu = 3.986004418e14
        earth = GravitySourceDesc((0, 0, 0), mu, velocity_m_s=(0, 4000, 0))
        world.set_analytic_gravity([earth])
        ids = [body_id(world.spawn(SpawnDesc((r, 0, 0), (0, 4000 + (mu*(1+e)/r)**.5, 0))))
               for r, e in [(6.6e6, 0), (7e6, .4)]]
        session = SimCoreSession(WebDisplayBridge(world, gravity_sources=[("Earth", earth)], position_scale=.001),
                                 RuntimeTimingState())
        try:
            session.snapshot()
            def decode(horizon=86400, **settings):
                result = session.handle(request("future_settings", future_horizon=horizon, future_samples=512,
                    future_priority_body_ids=ids, reference_body_id="Earth", **settings))
                assert result["ok"], result
                frame = session.future_frame()
                magic, size, offset = struct.unpack_from("<8sII", frame)
                uniform = settings.get("future_mode") == "uniform"
                assert magic == (b"CDE2FT1\0" if uniform else b"CDE2FT2\0") and offset % 8 == 0
                header = json.loads(frame[16:16+size])
                data = np.frombuffer(frame, dtype="<f8", offset=offset).reshape(-1, 4 if uniform else 7)
                return header, {t["id"]: data[t["offset"]:t["offset"]+t["count"]] for t in header["trails"]}
            header, tracks = decode(future_turns=1)
            assert header["sampling_kind"] == "sim-core-adaptive-hermite-v2" and set(tracks) == {"Earth", *ids}
            a, b = (tracks[bid] for bid in ids)
            assert len(a) != len(b) and 5000 < a[-1, 0] < 5500 < b[-1, 0] < 86400
            assert np.ptp(np.diff(b[:, 0])) > 1
            assert tracks["Earth"][-1, 0] == b[-1, 0] and tracks["Earth"][-1, 2] == pytest.approx(4*b[-1, 0])
            assert a[0, 1] == 6600
            assert a[0, 5] == pytest.approx(4 + (mu/6.6e6)**.5 * .001)
            np.testing.assert_equal(tracks["Earth"][:, 5], 4)
            _, fixed = decode(future_mode="adaptive_horizon")
            assert fixed["Earth"][-1, 0] == max(fixed[bid][-1, 0] for bid in ids)
            assert all(len(fixed[bid]) == 512 or fixed[bid][-1, 0] == 86400 for bid in ids)
            _, short = decode(horizon=6500, future_mode="adaptive_horizon")
            assert all(row[-1, 0] == 6500 for row in short.values())
            _, uniform = decode(future_mode="uniform")
            assert all(np.array_equal(row[:, 0], np.linspace(0, 86400, 512)) for row in uniform.values())
            fleet = ids + [body_id(world.spawn(SpawnDesc((7e6+i, 0, 0), (0, 8500, 0)))) for i in range(30)]
            session.snapshot()
            assert session.handle(request("future_settings", future_horizon=10, future_samples=128,
                future_priority_body_ids=["Earth", *fleet], reference_body_id="Earth"))["ok"]
            frame = session.future_frame()
            size = struct.unpack_from("<I",frame,8)[0]
            assert {trail["id"] for trail in json.loads(frame[16:16+size])["trails"]} == {"Earth", *fleet}
            assert session.handle(request("future_settings",future_horizon=0))["ok"]
            cleared = session.future_frame()
            size = struct.unpack_from("<I",cleared,8)[0]
            assert json.loads(cleared[16:16+size])["trails"] == [] and session.future_frame() is None
        finally:
            session.close()


def test_lod_snapshot_and_confirmed_boundary():
    with SimCoreWorld(SimConfig(worker_threads=2)) as world:
        source = GravitySourceDesc((0, 0, 0), 0, 1, velocity_m_s=(2, 0, 0))
        world.set_analytic_gravity([source])
        ids = [world.spawn(SpawnDesc((100+i*20, 0, 0), (0, 1, 0), bounding_radius_m=1,
                                     faction_id=i % 2, fuel_mass_kg=20)) for i in range(20)]
        bridge = WebDisplayBridge(world, gravity_sources=[("earth", source)], max_display_entities=4)
        bridge.flagship = ids[18]
        host = SimCoreSession(bridge, RuntimeTimingState())
        try:
            first, frame = host.snapshot()
            assert len(first["bodies"]) == 5 and body_id(ids[18]) in first["maneuver_capabilities"]["target_ids"]
            host.step(1)
            def call(name, **fields):
                return host.handle(request(name, stream_instance_id=bridge.instance_id, **fields))
            assert call("sim_core.focus", body_id=body_id(ids[19]), center_m=[300, 1, 0], radius_m=2)["ok"]
            catalog, frame = host.snapshot()
            assert catalog["metadata_revision"] == first["metadata_revision"]+1
            assert {body_id(ids[i]) for i in (10, 18, 19)} <= set(catalog["maneuver_capabilities"]["target_ids"])
            decoded = KinematicFrame.read(frame, catalog["metadata_revision"], 5)
            assert decoded.rows[0].tolist() == [2, 0, 0, 2, 0, 0]
            assert decoded.header["total_sim_entities"] == 20
            assert len(host.snapshot()) == 1
            bid = body_id(ids[19])
            plan = {"schema": "cde2.maneuver-plan.v1", "id": "transfer", "name": "Transfer", "revision": 1,
                    "body_id": bid, "segments": [{"id": "node-1", "kind": "impulse", "start_s": 0,
                    "isp_s": 300, "delta_v_m_s": .25, "direction": {"mode": "vector", "vector": [1, 0, 0]}}]}
            preview = call("maneuver.preview", body_id=bid, plan=plan, effective_time_s=1, samples=5, horizon_s=2)
            assert preview["ok"] and preview["preview"]["nodes"][0]["node_id"] == "node-1"
            assert call("maneuver.reference", body_id=bid, plan=plan, samples=2, horizon_s=2)["ok"]
            assert call("sim_core.coast", entity_id=body_id(ids[0]), expected_revision=1)["ok"]
            confirmation = request("maneuver.commit", body_id=bid, stream_instance_id=bridge.instance_id,
                                   preview_token=preview["preview_token"])
            ack = host.handle(confirmation)
            assert ack["ok"] and ack["revision"] == 2 and ack == host.handle(confirmation)
            assert not host.handle({**confirmation, "body_id": body_id(ids[0])})["ok"]
            assert not call("sim_core.coast", entity_id=bid, expected_revision=1)["ok"]
            events = host.step(2)
            assert any(row["event"] == "impulse" for row in events["events"])
            assert host.events_after(0)["events"] == events["events"]
            assert np.allclose(world.pack_kinematics(np.array([19]))[0],
                               np.array(preview["preview"]["final_states"][bid]).reshape(6))
            assert world.view_soa()["fuel_mass_kg"][19] == preview["preview"]["crafts"][0]["fuel_mass_kg"]
            assert len(host.snapshot()) == 1
        finally:
            host.close()


def test_slow_consumer_reconnect_and_concurrent_commands():
    with ExitStack() as stack:
        listener = stack.enter_context(socket.socket())
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(10)
        display_address = listener.getsockname()
        control_port = port()
        process = stack.enter_context(child("cde2.streams.sim_core_streamer", "--port", listener.getsockname()[1],
            "--control-port", control_port, "--workers", 4))

        def connect():
            sock, _ = listener.accept()
            sock.settimeout(5)
            wire = sock.makefile("rb")
            catalog = json.loads(wire.readline())
            assert catalog["type"] == "create_bodies"
            sock.sendall(b'{"type":"display_subscribe","kinematic_format":"cde2.kinematics.v1"}\n')
            return sock, wire, catalog

        def frame(wire, catalog):
            while line := wire.readline():
                size = binary_payload_length(line.rstrip(b"\n"))
                if size:
                    return KinematicFrame.read(wire.read(size), catalog["metadata_revision"], len(catalog["bodies"]))
            pytest.fail("Peer closed before a complete state")

        sock, wire, catalog = connect()
        instance = catalog["stream_instance_id"]
        assert len(catalog["bodies"]) == 512 and catalog["total_sim_entities"] == 10000
        stalled = frame(wire, catalog)
        def direct(name, **fields):
            return send_control_command("127.0.0.1", control_port, request(name, stream_instance_id=instance, **fields),
                                        timeout=5)
        def consume(current):
            received = {"type": "kinematic_received", "frame_sequence": current.header["frame_sequence"]}
            sock.sendall((json.dumps(received)+"\n").encode())
            return frame(wire, catalog)
        normal_start = time.monotonic()
        first_tick = stalled.header["tick"]
        while time.monotonic()-normal_start < 2:
            stalled = consume(stalled)
        normal_rate = (stalled.header["tick"] - first_tick) / (time.monotonic()-normal_start)
        start = time.monotonic()
        ticks = [direct("maneuver.status")["tick"]]
        for _ in range(8):
            time.sleep(.25)
            ticks.append(direct("maneuver.status")["tick"])
        assert time.monotonic()-start >= 2 and min(np.diff(ticks)) > 0, ticks
        paused = direct("runtime_timing", paused=True)
        assert paused["ok"]
        latest = consume(stalled)
        assert latest.header["tick"] == paused["tick"]
        blocked_rate = (ticks[-1]-ticks[0])/(time.monotonic()-start)
        print(f"Slow reader: {normal_rate:.1f} ticks/s reading, {blocked_rate:.1f} ticks/s stalled, "
              f"{ticks[-1]-ticks[0]} ticks in {time.monotonic()-start:.3f}s, resumed at paused tick {paused['tick']}")
        assert blocked_rate >= normal_rate * .75
        # A fragmented command followed immediately by another complete request.
        bid = catalog["bodies"][1]["body_id"]
        mutation = request("sim_core.coast", entity_id=bid, expected_revision=1, stream_instance_id=instance)
        line = json.dumps(mutation).encode()+b"\n"
        with socket.create_connection(("127.0.0.1", control_port), timeout=5) as control:
            control.sendall(line[:5])
            control.sendall(line[5:]+line)
            with control.makefile("rb") as replies:
                ack = json.loads(replies.readline())
                assert ack["ok"] and ack["revision"] == 2 and json.loads(replies.readline()) == ack
        with ThreadPoolExecutor(max_workers=12) as pool:
            acks = list(pool.map(lambda _: direct("sim_core.coast", entity_id=bid, expected_revision=2), range(32)))
        assert sum(a["ok"] for a in acks) == 1
        assert next(a["revision"] for a in acks if a["ok"]) == 3
        plan = {"schema": "cde2.maneuver-plan.v1", "id": "replay", "revision": 1, "body_id": bid,
                "segments": [{"id": "n", "kind": "impulse", "start_s": 0, "isp_s": 300,
                              "delta_v_m_s": .01, "direction": {"mode": "vector", "vector": [1,0,0]}}]}
        preview = direct("maneuver.preview", body_id=bid, plan=plan, effective_time_s=paused["time_s"],
                         samples=2, horizon_s=1)
        assert preview["ok"]
        assert direct("maneuver.commit", body_id=bid, preview_token=preview["preview_token"])["ok"]
        fd_dir = Path(f"/proc/{process.pid}/fd")
        fd_count = len(list(fd_dir.iterdir()))
        for cycle in range(6):
            if cycle == 0:
                listener.close()  # Keep the gateway offline through execution.
            sock.sendall(b'{"type":"com')
            wire.close()
            sock.close()
            if cycle == 0:
                assert direct("runtime_timing", paused=False)["ok"]
                deadline = time.monotonic() + 3
                while direct("maneuver.status")["tick"] == paused["tick"]:
                    assert time.monotonic() < deadline
                paused = direct("runtime_timing", paused=True)
                listener = stack.enter_context(socket.socket())
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind(display_address)
                listener.listen()
                listener.settimeout(10)
            sock, wire, new_catalog = connect()
            assert new_catalog["stream_instance_id"] == instance
            assert new_catalog["metadata_revision"] == catalog["metadata_revision"]
            assert frame(wire, new_catalog).header["tick"] == paused["tick"]
            assert new_catalog["event_sequence"] >= 1
            replay = direct("sim_core.events", after_sequence=0)
            assert sum(e["event"] == "impulse" and e["body_id"] == bid for e in replay["events"]) == 1
        wire.close()
        sock.close()
        assert len(list(fd_dir.iterdir())) <= fd_count + 2
        assert not Path(f"/proc/{process.pid}/task/{process.pid}/children").read_text().strip()


def test_production_browser_10000_by_512(tmp_path):
    tcp, web, control = port(), port(), port()
    env = dict(os.environ)
    env.setdefault("CDE2_STATIC_ROOT", str(Path(env["CDE2_SIM_CORE"]).parents[1] / "frontend"))
    # Exercise the production Worker with the actual native curve at a known
    # scale. One unzoomed semi-major axis spans 32 CSS pixels in the test camera.
    ecc, rp, mu = .92, 6.8e6, 3.986004418e14
    fixture = tmp_path / "eccentric.ft2"
    with SimCoreWorld(SimConfig(worker_threads=1)) as world:
        earth = GravitySourceDesc((0, 0, 0), mu)
        world.set_analytic_gravity([earth])
        ship = world.spawn(SpawnDesc((rp, 0, 0), (0, (mu*(1+ecc)/rp)**.5, 0)))
        session = SimCoreSession(WebDisplayBridge(world, gravity_sources=[("earth", earth)],
                                 position_scale=(1-ecc)/rp), RuntimeTimingState())
        try:
            session.snapshot()
            settings = session.handle(request("future_settings", future_horizon=300000, future_turns=1,
                future_priority_body_ids=[body_id(ship)], reference_body_id="earth"))
            assert settings["ok"]
            fixture.write_bytes(session.future_frame())
        finally:
            session.close()
    with child("cde2.dashboard", "--listen", f"127.0.0.1:{tcp}", "--port", web,
               "--control-target", f"127.0.0.1:{control}", env=env), child(
            "cde2.streams.sim_core_streamer", "--port", tcp, "--control-port", control):
        subprocess.run(["node", str(Path(__file__).with_name("browser.mjs")), f"http://127.0.0.1:{web}", str(fixture)],
                       check=True, timeout=90)


def test_websocket_credit_releases_only_the_latest_complete_frame():
    from tests.unit.test_dashboard_delivery import dashboard
    from cde2.dashboard.state_wire import STATE_FORMAT

    async def exercise():
        async with dashboard() as (server, http, url), http.ws_connect(url) as ws:
            await ws.send_json({"type": "display_subscribe", "state_format": STATE_FORMAT,
                                "kinematic_format": state_frame.FORMAT, "frame_credit": 1})
            await ws.send_json({"type": "command", "command": "ping"})
            assert (await ws.receive_json())["ok"]
            server.broadcast({"type": "init", "bodies": [], "sim_core_protocol": "cde2.sim-core.v1",
                              "stream_instance_id": "run", "metadata_revision": 1})
            assert (await ws.receive_json())["type"] == "init"
            def publish(seq):
                payload = state_frame.encode([], 1, 1, {"type": "state", "t": seq, "frame_sequence": seq})
                server.broadcast(KinematicFrame.read(payload, 1, 0))
            publish(1)
            assert KinematicFrame.read(await ws.receive_bytes(), 1, 0).header["frame_sequence"] == 1
            for seq in range(2, 301):
                publish(seq)
            server.broadcast({"type": "sim_core_events", "events": [{"event": "impulse"}]})
            assert (await ws.receive_json())["type"] == "sim_core_events"
            await ws.send_json({"type": "kinematic_received", "stream_instance_id": "run", "frame_sequence": 1})
            assert KinematicFrame.read(await ws.receive_bytes(), 1, 0).header["frame_sequence"] == 300
    asyncio.run(exercise())


def test_split_joined_and_truncated_binary_delivery():
    from cde2.dashboard.feed import _read_jsonl_socket
    catalog = {"type": "create_bodies", "tcp_delivery": "display", "sim_core_protocol": "cde2.sim-core.v1",
               "metadata_revision": 1, "bodies": []}
    head = json.dumps(catalog).encode()+b"\n"
    data = state_frame.encode([], 1, 1, {"type": "state", "t": 7, "frame_sequence": 1})
    framed = binary_envelope(data)
    for tail in (framed, framed[:-1], framed[:8]):
        packets = []
        with ExitStack() as stack:
            reader, writer = socket.socketpair()
            stack.enter_context(reader)
            stack.enter_context(writer)
            with ThreadPoolExecutor(max_workers=1) as pool:
                done = pool.submit(_read_jsonl_socket, reader, packets.append)
                writer.sendall(head[:7])
                writer.sendall(head[7:]+framed[:12])
                writer.sendall(framed[12:]+b'{"type":"sim_core_events","events":[]}\n'+tail)
                writer.shutdown(socket.SHUT_WR)
                done.result(timeout=3)
        states = [p for p in packets if isinstance(p, KinematicFrame)]
        assert [p.header["t"] for p in states] == ([7, 7] if tail == framed else [7])
