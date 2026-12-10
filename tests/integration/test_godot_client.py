"""Drive the playable Godot scene against the authenticated IAS15/Jolt encounter."""

from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import select
import shutil
import socket
import struct
import subprocess

import pytest

from cde2.game import godot_binary
from cde2.game.launcher import EncounterPublisher, authenticate, command, play
from cde2.game.world import Encounter


def test_godot_publisher_frame_order_and_quiet_pause():
    def read_available(peer):
        chunks = []
        while select.select([peer], [], [], 0)[0]:
            chunk = peer.recv(65536)
            assert chunk, "publisher closed the connection"
            chunks.append(chunk)
        return b"".join(chunks)

    def check_frame(data, snapshot, *, catalog=False, visuals=False):
        bodies = snapshot["bodies"]
        if catalog:
            line, data = data.split(b"\n", 1)
            directory = json.loads(line)
            assert (directory["op"], directory["session"]) == ("catalog", snapshot["session"])
            assert directory["bodies"] == [{k: v for k, v in b.items() if k != "position"} for b in bodies]
            assert ("ship_visuals" in directory) == visuals
        magic, count = struct.unpack_from("<4sI", data)
        assert (magic, count) == (b"G3P1", len(bodies))
        stop = 8 + count * 24
        assert data[8:stop] == b"".join(struct.pack("<3d", *b["position"]) for b in bodies)
        hud = json.loads(data[stop:])
        assert hud == {"op": "state", **{k: v for k, v in snapshot.items() if k != "bodies"}}

    sender, peer = socket.socketpair()
    with sender, peer, closing(Encounter()) as world:
        sender.settimeout(2.0)
        publisher = EncounterPublisher(sender)
        publisher.publish(world)
        check_frame(read_available(peer), world.state(), catalog=True, visuals=True)

        for _ in range(3):
            publisher.publish(world)
        assert read_available(peer) == b""
        session = world.service.instance_id
        command(world, {"op": "speed", "session": session})
        publisher.publish(world, hud_changed=True)
        hud = json.loads(read_available(peer))
        assert (hud["op"], hud["session"], hud["time_s"], hud["speed"]) == ("state", session, 0, 4)
        assert "bodies" not in hud and "ship_visuals" not in hud
        publisher.publish(world)
        assert read_available(peer) == b""

        world.reset()
        assert world.service.instance_id != session and world.sim.t == 0
        publisher.publish(world)
        check_frame(read_available(peer), world.state(), catalog=True, visuals=True)
        world.step()
        publisher.publish(world)
        check_frame(read_available(peer), world.state())
        while world.outcome == "approach" and world.sim.t < 30:
            world.step()
        assert world.outcome == "contact"
        publisher.publish(world)
        check_frame(read_available(peer), world.state(), catalog=True)


def test_godot_client(tmp_path):
    binary = godot_binary()
    if not binary:
        pytest.skip("optional Godot 4.6 client is not installed")
    root = Path(__file__).resolve().parents[2]
    project = shutil.copytree(root / "src/frontend/godot", tmp_path / "project",
                              ignore=shutil.ignore_patterns(".godot"))
    shutil.copyfile(root / "tests/godot/encounter_client.gd", project / "client_check.gd")
    token = secrets.token_urlsafe()
    with closing(Encounter()) as world, socket.socket() as listener, (tmp_path / "client.log").open("w+") as log:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        child = subprocess.Popen(
            [binary, "--headless", "--path", str(project), "--script", "res://client_check.gd",
             "--quit-after", "2400", "--", str(listener.getsockname()[1])],
            env={**os.environ, "CDE2_GAME_KEY": token, "XDG_DATA_HOME": str(tmp_path / "data")},
            stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            with authenticate(listener, child, token) as sock:
                try:
                    play(sock, world, child)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # The scene closes its own connection when its checks finish.
            code = child.wait(timeout=5)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
        log.seek(0)
        output = log.read()
        assert code == 0 and "CDE2_GODOT_CLIENT_OK" in output and "ERROR:" not in output, output
