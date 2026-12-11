"""Stream a native orbital constellation to a loopback Web Dashboard."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import math
import time

from cde2.runtime.delivery import TCPSink
from cde2.runtime.ipc_channel import BoundaryControlServer
from cde2.runtime.time_basis import time_basis_from_epoch
from cde2.runtime.timing import RuntimeTimingState
from cde2.sim_core import GravitySourceDesc, SimConfig, SimCoreWorld, SpawnDesc, WebDisplayBridge
from cde2.sim_core.session import SimCoreSession


def constellation(world, count):
    """SI circular initial states on separate, inclined orbital shells."""
    earth = GravitySourceDesc((0., 0., 0.), 3.986004418e14, 6_371_000.)
    world.set_analytic_gravity([earth])
    flagship = None
    for i in range(count):
        shell, member = divmod(i, 100)
        radius = 7_000_000. + 15_000. * shell
        angle = math.tau * (member / 100 + shell / 161.803398875)
        inclination = (shell % 12) * math.pi / 24
        c, s = math.cos(angle), math.sin(angle)
        ci, si = math.cos(inclination), math.sin(inclination)
        speed = math.sqrt(earth.mu_m3_s2 / radius)
        eid = world.spawn(SpawnDesc((radius*c, radius*s*ci, radius*s*si),
                                   (-speed*s, speed*c*ci, speed*c*si), bounding_radius_m=5.,
                                   fuel_mass_kg=250., max_thrust_n=200., faction_id=shell % 8))
        if flagship is None:
            flagship = eid
    return [("earth", earth)], flagship


def run(args):
    timing = RuntimeTimingState(time_scale=args.time_scale, output_fps=args.output_fps)
    with ExitStack() as resources:
        world = resources.enter_context(SimCoreWorld(SimConfig(worker_threads=args.workers, initial_capacity=args.entities)))
        gravity, flagship = constellation(world, args.entities)
        bridge = WebDisplayBridge(world, gravity_sources=gravity, max_display_entities=args.display_limit-len(gravity),
                                  position_scale=args.position_scale)
        bridge.flagship = flagship
        session = SimCoreSession(bridge, timing)
        resources.callback(session.close)
        basis = time_basis_from_epoch(args.epoch_utcgregorian) if args.epoch_utcgregorian else None

        def packets(baseline=False):
            output = session.snapshot(baseline=baseline)
            if basis and isinstance(output[0], dict):
                output[0] = {**output[0], "time_basis": basis}
            if args.control_port and isinstance(output[0], dict):
                output[0] = {**output[0], "control_endpoint": [args.control_host, args.control_port]}
            return output

        control = (resources.enter_context(BoundaryControlServer(args.control_host, args.control_port, timing.activity))
                   if args.control_port else None)
        sink = resources.enter_context(TCPSink(args.host, args.port, display=True, connect_async=True, frame_credit=True))
        sink.activity = timing.activity
        sink.set_baseline(lambda: packets(True))
        print(f"[sim_core] {args.entities} spacecraft, {args.display_limit} display rows, "
              f"{world.worker_threads} native workers", flush=True)
        next_step = next_display = time.monotonic()
        version = -1

        def direct(command):
            reply = session.handle(command)
            if reply["type"] == "runtime_timing":
                if reply.get("paused") and session.dirty_display:
                    for packet in packets():
                        sink.write(packet)
                sink.write(reply)
            return reply

        while args.t_end == 0 or world.time_s < args.t_end:
            timing.activity.clear()
            if control:
                control.drain(direct)
            for command in sink.pop_commands():
                sink.write(session.handle(command))
            clock = timing.snapshot()
            now = time.monotonic()
            if version != clock.version:
                next_step = next_display = now
                version = clock.version
            if session.dirty_display or (not clock.paused and now >= next_display):
                for packet in packets():
                    sink.write(packet)
                next_display = now + 1 / clock.output_fps
            future = session.future_frame()
            if future is not None:
                sink.write(future)
            status = session.changed_status()
            if status is not None:
                sink.write(status)
            if clock.paused:
                timing.activity.wait(.25)
                continue
            if args.realtime and now < next_step:
                timing.activity.wait(max(0, min(next_step, next_display) - now))
                continue
            dt = min(args.dt, args.t_end-world.time_s) if args.t_end else args.dt
            events = session.step(dt)
            if events:
                sink.write(events)
            next_step += dt / clock.time_scale
        for packet in packets():
            sink.write(packet)
        sink.write({"type": "end", "time": world.time_s})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    loopback = ("127.0.0.1", "localhost", "::1")
    parser.add_argument("--host", choices=loopback, default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7777)
    parser.add_argument("--control-host", choices=loopback, default="127.0.0.1")
    parser.add_argument("--control-port", type=int, default=0)
    parser.add_argument("--entities", type=int, default=10_000)
    parser.add_argument("--display-limit", type=int, default=512)
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--dt", type=float, default=.1)
    parser.add_argument("--t-end", type=float, default=0.)
    parser.add_argument("--position-scale", type=float, default=1.)
    parser.add_argument("--time-scale", type=float, default=1.)
    parser.add_argument("--output-fps", type=float, default=30.)
    parser.add_argument("--epoch-utcgregorian", default="")
    parser.add_argument("--realtime", action="store_true")
    args = parser.parse_args()
    if (not 0 < args.port <= 65535 or not 0 <= args.control_port <= 65535 or args.entities < 1
            or not 2 <= args.display_limit <= 1024 or args.workers < 0 or args.t_end < 0
            or not math.isfinite(args.t_end) or not .001 <= args.output_fps <= 240
            or not all(math.isfinite(x) and x > 0 for x in (args.dt, args.time_scale, args.position_scale))):
        parser.error("Invalid port, population, display limit, or timing parameters")
    try:
        run(args)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
