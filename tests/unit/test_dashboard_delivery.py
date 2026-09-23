"""Dashboard transport must stay bounded when a browser stops consuming."""
import asyncio
import json
import socket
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
