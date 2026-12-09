"""Drive the playable Godot scene against the authenticated IAS15/Jolt encounter."""

from contextlib import closing
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess

import pytest

from cde2.game import godot_binary
from cde2.game.launcher import authenticate, play
from cde2.game.world import Encounter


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
