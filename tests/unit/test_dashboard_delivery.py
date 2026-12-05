"""Dashboard transport must stay bounded when a browser stops consuming."""
import asyncio
import json
import socket
import struct
from contextlib import asynccontextmanager
from aiohttp import ClientSession, WSMsgType, web
import pytest

from cde2.dashboard import server as server_module
from cde2.dashboard.server import DashboardServer
from cde2.dashboard.__main__ import _broadcast_with_grouping
from cde2.dashboard.feed import _read_jsonl_socket
from cde2.runtime.future_wire import binary_envelope, encode_future_trails_packet


@asynccontextmanager
async def dashboard():
    server = DashboardServer(command_handler=lambda packet: True)
    server._loop = asyncio.get_running_loop()
    app = web.Application()
    app.router.add_get('/ws', server._ws_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        async with ClientSession() as session:
            try:
                yield server, session, f'http://127.0.0.1:{port}/ws'
            finally:
                for ws in tuple(server.clients):
                    await ws.close()
    finally:
        await runner.cleanup()


async def receive_until(ws, predicate):
    async with asyncio.timeout(3):
        while True:
            packet = await ws.receive_json()
            if predicate(packet):
                return packet


def test_paused_visual_edits_survive_browser_reconnect_with_existing_forecast():
    async def run():
        async with dashboard() as (server, session, url):
            init = {"type": "init", "bodies": [{"idx": 1, "body_id": "ship"}]}
            state = {"type": "state", "t": 7, "bodies": [{"idx": 1, "visual": {"geometry": "box"}}]}
            future = {"type": "future_trails", "t": 7, "trails": []}
            for packet in (init, state, future):
                server.broadcast(packet)
            for size in (16, 28):
                row = {"idx": 1, "body_id": "ship", "visual": {"icon_size_px": size}}
                server.broadcast({"type": "body_visuals", "ok": True, "request_id": str(size), "bodies": [row]})
            async with session.ws_connect(url) as late:
                assert await late.receive_json() == init
                assert await late.receive_json() == state
                assert await late.receive_json() == {"type": "body_visuals", "ok": True, "bodies": [row]}
                assert await late.receive_json() == future
            server.broadcast(init)
            server.broadcast(state)
            server.broadcast(future)
            async with session.ws_connect(url) as fresh:
                assert [await fresh.receive_json() for _ in range(3)] == [init, state, future]

    asyncio.run(run())


def test_live_fp64_state_negotiates_per_socket_and_recovers_full_metadata():
    from cde2.dashboard.orbital import ORBIT_KEYS
    from cde2.dashboard.state_wire import FIELDS, STATE_FORMAT

    async def run():
        async with dashboard() as (server, session, url):
            async with session.ws_connect(url) as modern, session.ws_connect(url) as legacy:
                await modern.send_json({"type": "display_subscribe", "state_format": STATE_FORMAT})
                await modern.send_json({"type": "command", "command": "ping"})
                assert (await modern.receive_json())["type"] == "command_ack"
                orbit = {key: i + .125 for i, key in enumerate(ORBIT_KEYS)}
                orbit["P"] = None
                row = {**dict.fromkeys(FIELDS, 0.), "idx": 17, "body_id": "ship", "x": 1e13 + .125,
                       "tags": {"group": "ship", "value": True}, "display_name": "测试船", "orbit": orbit}
                state = {"type": "state", "t": 1.e8, "authoritative_time_s": 1.e8 + .05, "bodies": [row]}
                server.broadcast(state)
                layout = await modern.receive_json()
                assert layout["type"] == "state_layout" and layout["bodies"] == [
                    {k: v for k, v in row.items() if k not in FIELDS and k != "orbit"}]
                wire = await modern.receive_bytes()
                magic, revision, count, length, offset = struct.unpack_from("<8sIIII", wire)
                assert (magic, revision, count) == (b"CDE2POS1", layout["revision"], 1)
                assert json.loads(wire[24:24+length]) == {k: v for k, v in state.items() if k != "bodies"}
                assert len(wire) == offset + 29*8
                assert struct.unpack_from("<d", wire, offset)[0] == row["x"]
                assert await legacy.receive_json() == state
                # Caller-owned nested metadata cannot mutate a retained frame.
                row["tags"]["value"] = 1
                async with session.ws_connect(url) as late:
                    restored = await late.receive_json()
                    assert restored == {**state, "bodies": [{**row, "tags": {"group": "ship", "value": True}}]}
                    assert restored["bodies"][0]["tags"]["value"] is True
                server.broadcast(state)
                new_layout = await modern.receive_json()
                assert new_layout["revision"] != revision and new_layout["bodies"][0]["tags"] == row["tags"]
                assert type(new_layout["bodies"][0]["tags"]["value"]) is int
                await modern.receive_bytes()
                assert await legacy.receive_json() == state
                row["vx"] = -1.5e-12
                server.broadcast(state)
                updated = await modern.receive_bytes()
                assert struct.unpack_from("<d", updated, offset + 3*8)[0] == row["vx"]
                assert await legacy.receive_json() == state
                for exceptional in ({**state, "sample_kind": 2}, {**state, "bodies": [{"idx": 18, "x": 1}]}):
                    server.broadcast(exceptional)
                    assert await modern.receive_json() == await legacy.receive_json() == exceptional
                server.broadcast({"type": "init", "bodies": []})
                assert (await modern.receive_json())["type"] == "init"
                server.broadcast(state)
                assert (await modern.receive_json())["revision"] > new_layout["revision"]
                await modern.receive_bytes()
    asyncio.run(run())


def test_sparse_status_mixed_clients_late_join_and_disconnect():
    from cde2.maneuvers.state_stream import STATE_PROTOCOL

    async def run():
        async with dashboard() as (server, session, url):
            async with session.ws_connect(url) as modern, session.ws_connect(url) as legacy:
                baseline = {"type": "maneuver_state", "stream_instance_id": "s", "state_revision": 1,
                            "event_sequence": 0, "context_revision": 1, "time_s": 1,
                            "crafts": [{"body_id": "a", "fuel_mass_kg": 100}, {"body_id": "b", "fuel_mass_kg": 90}]}
                server.broadcast(baseline)
                assert await modern.receive_json() == await legacy.receive_json() == baseline
                await modern.send_json({"type": "command", "command": "maneuver.status", "state_protocol": STATE_PROTOCOL})
                await receive_until(modern, lambda p: p["type"] == "command_ack")
                delta = {**baseline, "type": "maneuver_state_delta", "schema": STATE_PROTOCOL, "base_state_revision": 1,
                         "state_revision": 2, "time_s": 2,
                         "crafts": [{"body_id": "b", "status": "running", "fuel_mass_kg": 88}]}
                server.broadcast(delta)
                assert await modern.receive_json() == delta
                full = await legacy.receive_json()
                assert full == {**baseline, "state_revision": 2, "time_s": 2,
                                "crafts": [baseline["crafts"][0], delta["crafts"][0]]}
                position = {"type": "state", "t": 2.5, "authoritative_time_s": 3}
                server.broadcast(position)
                assert await modern.receive_json() == await legacy.receive_json() == position
                async with session.ws_connect(url) as late:
                    assert await late.receive_json() == position
                    assert await late.receive_json() == full
                    next_delta = {**delta, "base_state_revision": 2, "state_revision": 3, "time_s": 3,
                                  "crafts": [{**delta["crafts"][0], "fuel_mass_kg": 86}]}
                    server.broadcast(next_delta)
                    assert await modern.receive_json() == next_delta
                    assert await legacy.receive_json() == await late.receive_json() == {
                        **full, "state_revision": 3, "time_s": 3, "crafts": [full["crafts"][0], next_delta["crafts"][0]]}
                server.broadcast({"type": "stream_delivery", "connected": False})
                with pytest.raises(ValueError, match="baseline"):
                    server.broadcast(delta)
    asyncio.run(run())


def test_binary_future_crosses_real_tcp_grouping_and_websocket_before_following_state():
    async def run():
        async with dashboard() as (server, session, url):
            async with session.ws_connect(url) as ws:
                payload = encode_future_trails_packet({'type': 'future_trails', 'time': 1e8,
                    'trails': [{'idx': 3, 'body_id': 'earth', 'points': [[1e8, 1, 2, 3], [1e8+120, 4, 5, 6]]}]})
                broadcast = _broadcast_with_grouping(server, 6.6743e-11)
                # Exercise the production mixed JSONL/binary reader, including
                # partial envelope/payload boundaries and a following JSON frame.
                with socket.socket() as listener, socket.socket() as writer:
                    listener.bind(('127.0.0.1', 0))
                    listener.listen()
                    writer.connect(listener.getsockname())
                    reader, _ = listener.accept()
                    with reader:
                        task = asyncio.create_task(asyncio.to_thread(_read_jsonl_socket, reader, broadcast))
                        packet = binary_envelope(payload) + json.dumps({'type': 'snapshot', 'time': 1e8+120, 'bodies': []}).encode() + b'\n'
                        for offset in range(0, len(packet), 13):
                            writer.sendall(packet[offset:offset+13])
                        writer.shutdown(socket.SHUT_WR)
                        await asyncio.wait_for(task, 3)
                message = await asyncio.wait_for(ws.receive(), 3)
                assert message.type == WSMsgType.BINARY and message.data == payload
                assert (await receive_until(ws, lambda p: p.get('type') == 'state'))['t'] == 1e8+120
    asyncio.run(run())


@pytest.mark.parametrize('mode,window', [('display', 60), ('display', 0), ('reliable', 60), (None, 60)])
def test_tcp_backlog_only_replaces_opted_in_telemetry_between_barriers(mode, window, monkeypatch):
    from cde2.dashboard import feed

    # Hold the drain deadline fixed so this checks the wire order, independent of CPU load.
    monkeypatch.setattr(feed, '_DISPLAY_DRAIN_SECONDS', window)
    baseline = {'type': 'create_bodies', 'metadata_revision': 1, 'bodies': []}
    if mode:
        baseline['tcp_delivery'] = mode
    def state(t, **extra):
        return {'type': 'snapshot', 'time': t, 'metadata_revision': 1, 'bodies': [], **extra}
    def status(t):
        return {'type': 'maneuver_state', 't': t}
    event = {'type': 'maneuver_event', 't': 7}
    binary = b'prediction'
    packets = [baseline, state(1), status(1), state(2), status(2), state(3),
               state(4, sample_kind=2), state(5, trajectory_events=[{'time_s': 5}]),
               state(6), event, state(8), binary, state(9),
               {'type': 'runtime_seek', 't': 10}, state(11), state(12, metadata_revision=2)]
    writer, reader = socket.socketpair()
    with writer, reader:
        writer.sendall(b''.join(binary_envelope(p) if isinstance(p, bytes)
                                else json.dumps(p).encode() + b'\n' for p in packets))
        writer.shutdown(socket.SHUT_WR)
        seen = []
        with pytest.raises(ValueError, match='baseline'):
            _read_jsonl_socket(reader, seen.append)
    assert [p['type'] for p in seen[:2]] == ['init', 'stream_delivery']
    emitted = [(p['type'], p['t']) if isinstance(p, dict) else p for p in seen[2:]]
    expected = ([('maneuver_state', 2), ('state', 3)] if mode == 'display' and window else
                [('state', 1), ('maneuver_state', 1), ('state', 2), ('maneuver_state', 2), ('state', 3)])
    assert emitted == expected + [('state', 4), ('state', 5), ('state', 6), ('maneuver_event', 7),
                                  ('state', 8), binary, ('state', 9), ('runtime_seek', 10), ('state', 11)]


def test_display_reader_flushes_when_idle_and_before_incomplete_binary_payload():
    async def run():
        seen = asyncio.Queue()
        loop = asyncio.get_running_loop()
        writer, reader = socket.socketpair()
        with writer, reader:
            task = asyncio.create_task(asyncio.to_thread(
                _read_jsonl_socket, reader, lambda p: loop.call_soon_threadsafe(seen.put_nowait, p)))
            async def receive():
                return await asyncio.wait_for(seen.get(), 3)
            try:
                writer.sendall(b'{"type":"create_bodies","metadata_revision":1,"tcp_delivery":"display"}\n'
                               b'{"type":"snapshot","metadata_revision":1,"time":1}\n')
                assert (await receive())['type'] == 'init'
                assert (await receive())['type'] == 'stream_delivery'
                assert (await receive())['t'] == 1
                frame = binary_envelope(b'prediction')
                writer.sendall(b'{"type":"snapshot","metadata_revision":1,"time":2}\n' + frame[:-2])
                assert (await receive())['t'] == 2
                writer.sendall(frame[-2:])
                assert await receive() == b'prediction'
            finally:
                writer.shutdown(socket.SHUT_WR)
                await asyncio.wait_for(task, 3)
    asyncio.run(run())


def test_slow_browser_has_one_sender_and_does_not_block_other_browsers():
    async def run():
        async with dashboard() as (server, session, url):
            slow = await session.ws_connect(url)
            slow_server = next(iter(server.clients))
            release = asyncio.Event()
            entered = asyncio.Event()
            original = slow_server.send_str
            calls = 0

            async def blocked(text, **kwargs):
                nonlocal calls
                calls += 1
                entered.set()
                await release.wait()
                await original(text, **kwargs)

            slow_server.send_str = blocked
            fast = await session.ws_connect(url)
            try:
                server.broadcast({'type': 'state', 't': 0, 'bodies': []})
                await asyncio.wait_for(entered.wait(), 2)
                # Exercise the actual feed-thread -> event-loop handoff.
                def produce():
                    for t in range(1, 10001):
                        server.broadcast({'type': 'state', 't': t, 'bodies': []})
                        server.broadcast({'type': 'maneuver_state', 't': t, 'crafts': []})
                await asyncio.to_thread(produce)
                await receive_until(fast, lambda p: p.get('t') == 10000)
                assert calls == 1, f'{calls} concurrent sends accumulated behind one slow browser'
                release.set()
                await receive_until(slow, lambda p: p.get('t') == 10000)
                assert calls <= 3, 'obsolete telemetry should be replaced before sending'
            finally:
                release.set()
                await slow.close()
                await fast.close()
    asyncio.run(run())


def test_coalescing_keeps_events_commands_and_binary_prediction_in_order():
    async def run():
        async with dashboard() as (server, session, url):
            ws = await session.ws_connect(url)
            server_ws = next(iter(server.clients))
            release, entered, acknowledged = asyncio.Event(), asyncio.Event(), asyncio.Event()
            original = server_ws.send_str

            async def blocked(text, **kwargs):
                entered.set()
                await release.wait()
                await original(text, **kwargs)

            server_ws.send_str = blocked
            server.set_command_handler(lambda packet: acknowledged.set() or True)
            try:
                server.broadcast({'type': 'state', 't': 0})
                await asyncio.wait_for(entered.wait(), 2)
                for t in (1, 2):
                    server.broadcast({'type': 'state', 't': t})
                server.broadcast({'type': 'maneuver_event', 'event': 'burn_completed'})
                for t in (3, 4):
                    server.broadcast({'type': 'state', 't': t})
                server.broadcast({'type': 'future_trails', 'trails': []})
                server.broadcast(b'older binary prediction')
                server.broadcast(b'latest binary prediction')
                await ws.send_json({'type': 'command', 'command': 'test', 'request_id': 'ack'})
                await asyncio.wait_for(acknowledged.wait(), 2)
                server.broadcast({'type': 'init', 'stream_instance_id': 'new'})
                server.broadcast({'type': 'state', 't': 5})
                release.set()
                async with asyncio.timeout(3):
                    assert (await ws.receive_json())['t'] == 0
                    assert (await ws.receive_json())['t'] == 2
                    assert (await ws.receive_json())['event'] == 'burn_completed'
                    assert (await ws.receive_json())['t'] == 4
                    assert await ws.receive_bytes() == b'latest binary prediction'
                    assert (await ws.receive_json())['request_id'] == 'ack'
                    assert (await ws.receive_json())['stream_instance_id'] == 'new'
                    assert (await ws.receive_json())['t'] == 5
            finally:
                release.set()
                await ws.close()
    asyncio.run(run())


@pytest.mark.parametrize('limit', ['bytes', 'messages', 'timeout'])
def test_overloaded_client_is_closed_and_sender_is_reclaimed(monkeypatch, limit):
    if limit == 'bytes':
        monkeypatch.setattr(server_module, 'MAX_PENDING_BYTES', 100)
    elif limit == 'messages':
        monkeypatch.setattr(server_module, 'MAX_PENDING_MESSAGES', 2)
    else:
        monkeypatch.setattr(server_module, 'SEND_TIMEOUT_SECONDS', .02)

    async def run():
        async with dashboard() as (server, session, url):
            ws = await session.ws_connect(url)
            server_ws = next(iter(server.clients))
            entered, release = asyncio.Event(), asyncio.Event()

            async def blocked(text, **kwargs):
                entered.set()
                await release.wait()

            server_ws.send_str = blocked
            server.broadcast({'type': 'state', 't': 0})
            await asyncio.wait_for(entered.wait(), 2)
            if limit == 'bytes':
                server.broadcast(b'x' * 101)
                release.set()
            elif limit == 'messages':
                for _ in range(3):
                    server.broadcast({'type': 'maneuver_event'})
                release.set()
            async with asyncio.timeout(3):
                closed = await ws.receive()
                assert closed.type == WSMsgType.CLOSE
                assert closed.data == 1013
            await ws.close()
            for _ in range(10):
                await asyncio.sleep(0)
            assert not server.clients
            assert not server._client_state
            assert not [task for task in asyncio.all_tasks() if task.get_name() == 'dashboard-sender']
    asyncio.run(run())


def test_reconnect_after_init_does_not_replay_previous_stream_state_or_prediction():
    async def run():
        async with dashboard() as (server, session, url):
            server.broadcast({'type': 'init', 'stream_instance_id': 'old', 'bodies': []})
            server.broadcast({'type': 'state', 't': 100, 'bodies': []})
            server.broadcast(b'old prediction')
            server.broadcast({'type': 'init', 'stream_instance_id': 'new', 'bodies': []})
            ws = await session.ws_connect(url)
            assert (await ws.receive_json())['stream_instance_id'] == 'new'
            await ws.send_json({'type': 'command', 'command': 'test', 'request_id': 'barrier'})
            packet = await ws.receive_json()
            assert packet['type'] == 'command_ack', 'stale state/prediction crossed a stream boundary'
            await ws.close()
    asyncio.run(run())
