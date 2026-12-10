from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import select
import shutil
import signal
import socket
import subprocess
import tempfile
import time

from cde2.runtime.paths import runtime_paths
from . import godot_binary
from .native_stream import send_positions
from .world import Encounter, TICK


def _json_line(data):
    return (json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()


class EncounterPublisher:
    """One ordered stream and its last successfully delivered state."""

    def __init__(self, sock):
        self.sock = sock
        self.session = None
        self.catalog = None
        self.time_s = None
        self.hud_line = None

    def publish(self, world, *, hud_changed=False):
        session = world.service.instance_id
        catalog = world.body_catalog
        time_s = float(world.sim.t)
        new_session = session != self.session
        new_catalog = new_session or catalog is not self.catalog
        new_positions = new_catalog or time_s != self.time_s
        if not new_positions and not hud_changed:
            return

        if new_catalog:
            message = {"op": "catalog", "session": session, "bodies": catalog}
            if new_session:
                message["ship_visuals"] = world.catalog.visuals(world.ship_types)
            self.sock.sendall(_json_line(message))
        hud_line = _json_line({"op": "state", **world.hud_state()})
        if new_positions:
            # The native sender borrows the live array until XYZ and its HUD commit are written.
            send_positions(self.sock, world.position_rows, hud_line)
        elif hud_line != self.hud_line:
            self.sock.sendall(hud_line)
        self.session, self.catalog, self.time_s, self.hud_line = session, catalog, time_s, hud_line


def command(world, message):
    if message.get("session") != world.service.instance_id:
        raise ValueError("This command belongs to an earlier encounter")
    op = message.get("op")
    if op == "pause":
        world.cancel()
        world.paused = not world.paused
    elif op == "speed":
        world.speed = 4 if world.speed == 1 else 1
    elif op == "preview":
        world.plan(message.get("side"))
    elif op == "confirm":
        world.confirm(message.get("token"))
    elif op == "cancel":
        world.cancel()
    elif op == "reset":
        world.reset()
    else:
        raise ValueError("Unknown game command")


def play(sock, world, child):
    buffer = b""
    publisher = EncounterPublisher(sock)
    previous, accumulator = time.monotonic(), 0.0
    session, last_event = None, 0
    while child.poll() is None:
        stamp = time.monotonic()
        if not world.paused:
            accumulator += min(stamp - previous, 0.25) * world.speed
            while accumulator >= TICK:
                roster = world.body_catalog
                outcome = world.outcome
                world.step()
                accumulator -= TICK
                if roster is not world.body_catalog or outcome != world.outcome:
                    publisher.publish(world)
        else:
            accumulator = 0.0
        previous = stamp
        hud_changed = world.poll()
        if session != world.service.instance_id:
            session, last_event = world.service.instance_id, 0
        for event in world.events:
            if event["sequence"] > last_event:
                print("encounter", json.dumps(event), flush=True)
                last_event = event["sequence"]
        publisher.publish(world, hud_changed=hud_changed)
        if not select.select([sock], [], [], 0.05)[0]:
            continue
        chunk = sock.recv(8192)
        if not chunk:
            return
        buffer += chunk
        if len(buffer) > 32768:
            raise ValueError("Game command exceeds the protocol limit")
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            try:
                message = json.loads(line)
                if not isinstance(message, dict):
                    raise ValueError("Expected a command object")
                command(world, message)
            except (UnicodeError, ValueError) as error:
                sock.sendall(_json_line({"error": str(error)}))
            # Commit each command in stream order before reading the next one.
            publisher.publish(world, hud_changed=True)


def authenticate(listener, child, token):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline and child.poll() is None:
        if not select.select([listener], [], [], 0.25)[0]:
            continue
        sock, _ = listener.accept()
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(2)
        try:
            # No commands are accepted before the client receives its first state.
            with sock.makefile("rb") as reader:
                if secrets.compare_digest(reader.readline(128), token.encode() + b"\n"):
                    return sock
        except OSError:
            pass
        sock.close()
    raise RuntimeError("Godot did not connect to the encounter")


def main():
    binary = godot_binary()
    if not binary:
        raise RuntimeError("Install Godot 4.6 in WSL or set CDE2_GODOT to its Linux executable")
    paths = runtime_paths()
    project = paths.app_root / "godot"
    if not project.is_dir():
        project = paths.app_root / "src/frontend/godot"
    scratch = paths.temp_root / "godot"
    scratch.mkdir(parents=True, exist_ok=True)
    world = Encounter()
    try:
        with tempfile.TemporaryDirectory(dir=scratch) as tmp, socket.socket() as listener:
            staged = shutil.copytree(project, Path(tmp) / "project", ignore=shutil.ignore_patterns(".godot"))
            listener.bind(("127.0.0.1", 0))
            listener.listen(2)
            token = secrets.token_urlsafe()
            env = {**os.environ, "CDE2_GAME_KEY": token, "XDG_DATA_HOME": str(Path(tmp) / "data")}
            child = subprocess.Popen([binary, "--path", str(staged), "--", str(listener.getsockname()[1])], env=env)
            try:
                with authenticate(listener, child, token) as sock:
                    print("Godot connected | Earth–Moon | 10 spacecraft", flush=True)
                    try:
                        play(sock, world, child)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
            finally:
                if child.poll() is None:
                    child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
    finally:
        world.close()


def run():
    def stop(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        main()
    except KeyboardInterrupt:
        pass
