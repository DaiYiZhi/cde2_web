"""Isolated real Dashboard/streamer endpoint for browser maneuver acceptance.

Only frontend assets are proxied to the test Vite server. WebSocket commands,
TCP forwarding, returned state and predictions use the production code.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from aiohttp import ClientSession, web

from cde2.dashboard.__main__ import _broadcast_with_grouping
from cde2.dashboard.feed import StreamCommandChannel
from cde2.dashboard.server import DashboardServer
from test_maneuver_runtime import ROOT, streamer


async def main() -> None:
    upstream, output, backend = sys.argv[1:]
    scratch = Path(output)
    scratch.mkdir(parents=True, exist_ok=True)
    source = json.loads((ROOT / "examples/inputs/maneuver_earth_orbit.json").read_text())
    source["bodies"][1].update(body_id="probe_1", display_name="Probe 1")
    input_path = scratch / "scene.json"
    input_path.write_text(json.dumps(source))
    channel = StreamCommandChannel()
    dashboard = DashboardServer(command_handler=channel.send)
    dashboard._loop = asyncio.get_running_loop()
    broadcast = _broadcast_with_grouping(dashboard, source["G"])

    async with ClientSession() as http:
        async def frontend(request: web.Request) -> web.Response:
            async with http.get(upstream + str(request.rel_url)) as response:
                return web.Response(body=await response.read(), status=response.status,
                                    headers={key: response.headers[key] for key in ("Content-Type", "Cache-Control")
                                             if key in response.headers})

        app = web.Application()
        app.router.add_get("/ws", dashboard._ws_handler)
        app.router.add_get("/{path:.*}", frontend)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            with streamer(scratch, backend, command_channel=channel, broadcast=broadcast, input_path=input_path) as (send, receive, _):
                receive(lambda p: p["type"] == "create_bodies")
                send("runtime_timing", paused=True)
                receive(lambda p: p["type"] == "runtime_timing" and p.get("paused"))
                if backend == "rails":
                    send("add_body", body_id="probe_1", display_name="Probe 1", group="ship",
                         x=7000000, y=0, z=0, vx=0, vy=7546.053, vz=0)
                    receive(lambda p: p["type"] == "create_bodies" and "probe_1" in p["maneuver_capabilities"]["target_ids"])
                print(json.dumps({"url": f"http://127.0.0.1:{runner.addresses[0][1]}"}), flush=True)
                # The parent closes stdin in its finally block, even on assertion failure.
                await asyncio.to_thread(sys.stdin.readline)
        finally:
            for client in list(dashboard.clients):
                await client.close()
            await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
