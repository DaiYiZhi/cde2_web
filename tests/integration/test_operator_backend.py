"""API and run-id lifecycle tests for the local operator backend."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import os
import signal
import socket
import struct
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import WSCloseCode, WSMsgType
from aiohttp.test_utils import TestClient, TestServer

import cde2.operator.app as operator_app
from cde2.operator.app import (
    AUTH_HEADER,
    CONTROLLER_KEY,
    INSTANCE_KEY,
    SHUTDOWN_KEY,
    STATIC_ROOT_KEY,
    _root_fingerprint,
    _write_instance_state,
    create_operator_app,
    stop_operator,
)
from cde2.operator.commands import CommandSpec
from cde2.operator.controller import (
    OperatorController,
    OperatorError,
    _port_available,
    _service_signature,
)
from cde2.operator.events import EventHub
from cde2.operator.models import default_config
from cde2.operator.supervisor import ProcessSupervisor, RunConflict, SupervisorError
from tests._support import REPO_ROOT


ROOT = REPO_ROOT


def _minimal_rail_bytes() -> bytes:
    header = json.dumps(
        {
            "schema": "cde2.trajectory_rails.v1",
            "frame_count": 1,
            "body_count": 1,
            "sample_dt_seconds": 3600.0,
            "bodies": [{"body_id": "sun", "display_name": "Sun"}],
        },
        separators=(",", ":"),
    ).encode("utf-8")
    return b"CDE2TRK1" + struct.pack("<I", len(header)) + header + struct.pack("<6d", *([0.0] * 6))


async def _wait_until(predicate, timeout: float, message: str) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(message)
        await asyncio.sleep(0.02)


@pytest.mark.skipif(os.name == "nt", reason="the installed runtime performs admission in Linux")
def test_port_probe_allows_time_wait_but_rejects_a_live_listener() -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    accepted: socket.socket | None = None
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        port = int(listener.getsockname()[1])
        listener.listen(1)
        assert not _port_available("127.0.0.1", port)

        client.settimeout(2.0)
        client.connect(("127.0.0.1", port))
        accepted, _ = listener.accept()
        accepted.shutdown(socket.SHUT_WR)
        accepted.close()
        accepted = None
        assert client.recv(1) == b""
        client.close()
        listener.close()

        # The server side actively closed an established connection, leaving
        # its local port in TIME_WAIT.  A bare bind reproduces the old false
        # conflict, while the real listener's SO_REUSEADDR semantics allow an
        # immediate safe restart.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as bare_probe:
            with pytest.raises(OSError):
                bare_probe.bind(("127.0.0.1", port))
        assert _port_available("127.0.0.1", port)
    finally:
        if accepted is not None:
            accepted.close()
        client.close()
        listener.close()


def test_use_generated_rails_requires_the_temp_output_before_committing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        temp_root = tmp_path / "runtime-temp"
        data_root = tmp_path / "runtime-data"
        monkeypatch.setenv("CDE2_TEMP_ROOT", str(temp_root))
        monkeypatch.setenv("CDE2_DATA_ROOT", str(data_root))
        controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
        try:
            assert controller.config.streamer.rails_path == "data/rails/solar_system_de440.trk"
            assert controller.config.ephemeris.rails_output_path == (
                "temp/ephemeris/rails/solar_system_de440.trk"
            )
            with pytest.raises(OperatorError) as missing_rebound:
                await controller._use_ephemeris_output(rails=False)
            assert missing_rebound.value.code == "file_missing"
            assert missing_rebound.value.details["path"] == "ephemeris.reboundOutputPath"
            assert controller.revision == 0

            with pytest.raises(OperatorError) as captured:
                await controller._use_ephemeris_output(rails=True)
            assert captured.value.code == "file_missing"
            assert captured.value.details["path"] == "ephemeris.railsOutputPath"
            assert controller.revision == 0

            generated = temp_root / "ephemeris" / "rails" / "solar_system_de440.trk"
            generated.parent.mkdir(parents=True)
            canonical = data_root / "rails" / "solar_system_de440.trk"
            canonical.parent.mkdir(parents=True)
            canonical.write_bytes(b"previous canonical Rail")
            generated.write_bytes(b"CDE2TRK1")
            with pytest.raises(OperatorError) as invalid:
                await controller._use_ephemeris_output(rails=True)
            assert invalid.value.code == "invalid_rail_output"
            assert controller.revision == 0
            assert canonical.read_bytes() == b"previous canonical Rail"

            generated.write_bytes(_minimal_rail_bytes())
            await controller._use_ephemeris_output(rails=True)

            assert controller.revision == 1
            assert controller.config.streamer.rails_path == "data/rails/solar_system_de440.trk"
            assert controller.config.jolt.rails_path == "data/rails/solar_system_de440.trk"
            assert controller.config.ephemeris.rails_output_path == (
                "temp/ephemeris/rails/solar_system_de440.trk"
            )
            assert generated.is_file()
            assert canonical.read_bytes() == generated.read_bytes()
        finally:
            await controller.shutdown()

    asyncio.run(scenario())


def test_use_download_keys_updates_bsp_and_tls_paths_atomically(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
        try:
            controller.config = dataclasses.replace(
                controller.config,
                ephemeris=dataclasses.replace(
                    controller.config.ephemeris,
                    bsp_paths=("data/spice/old-selection.bsp",),
                    download_kernels=("de440", "naif0012", "future_kernel"),
                    tls_path="data/spice/naif0012.tls",
                ),
            )

            details = await controller._use_download_keys()

            assert details["unknownKeys"] == ["future_kernel"]
            assert controller.revision == 1
            assert controller.config.ephemeris.bsp_paths == (
                "third_party/ephemeris/kernels/de440.bsp",
            )
            assert controller.config.ephemeris.tls_path == (
                "third_party/ephemeris/kernels/naif0012.tls"
            )
            stored = controller.store.load()
            assert stored.revision == 1
            assert stored.config.ephemeris == controller.config.ephemeris
        finally:
            await controller.shutdown()

    asyncio.run(scenario())


def test_use_download_keys_with_only_tls_preserves_the_existing_bsp_selection(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
        try:
            selected_bsp = ("third_party/ephemeris/kernels/custom-selection.bsp",)
            controller.config = dataclasses.replace(
                controller.config,
                ephemeris=dataclasses.replace(
                    controller.config.ephemeris,
                    bsp_paths=selected_bsp,
                    download_kernels=("naif0012",),
                    tls_path="data/ephemeris/naif0012.tls",
                ),
            )

            details = await controller._use_download_keys()

            assert details["unknownKeys"] == []
            assert controller.revision == 1
            assert controller.config.ephemeris.bsp_paths == selected_bsp
            assert controller.config.ephemeris.tls_path == (
                "third_party/ephemeris/kernels/naif0012.tls"
            )
        finally:
            await controller.shutdown()

    asyncio.run(scenario())


def test_ephemeris_preflight_rejects_an_empty_bsp_selection(tmp_path: Path) -> None:
    controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
    controller._require_file = lambda value, field: None  # type: ignore[method-assign]
    config = dataclasses.replace(
        controller.config,
        ephemeris=dataclasses.replace(controller.config.ephemeris, bsp_paths=()),
    )

    with pytest.raises(OperatorError) as captured:
        controller._preflight_ephemeris(config)

    assert captured.value.status == 422
    assert len(captured.value.issues) == 1
    issue = captured.value.issues[0]
    assert issue.path == "ephemeris.bspPaths"
    assert "BSP" in issue.message


def test_supervisor_requires_exact_run_id_and_bounds_logs(tmp_path: Path) -> None:
    async def scenario() -> None:
        events = EventHub()
        supervisor = ProcessSupervisor(events, stop_timeout=1.0)
        config = default_config(ROOT)
        spec = CommandSpec(
            "test",
            (sys.executable, "-c", "import time; print('ready', flush=True); time.sleep(30)"),
            str(tmp_path),
        )
        record, created = await supervisor.start("streamer", spec, config, 1, "preview")
        assert created and record.run_id
        same, created = await supervisor.start("streamer", spec, config, 1, "preview")
        assert same.run_id == record.run_id and not created
        with pytest.raises(RunConflict):
            await supervisor.stop("streamer", "stale-run-id")
        await supervisor.stop("streamer", record.run_id)
        assert record.state == "stopped"
        entries, _, _ = supervisor.logs.query(run_id=record.run_id)
        assert any("ready" in entry["message"] for entry in entries)
        await supervisor.shutdown()

    asyncio.run(scenario())


def test_parent_exit_is_final_even_when_grandchild_inherits_stdout(tmp_path: Path) -> None:
    async def scenario() -> None:
        supervisor = ProcessSupervisor(EventHub(), stop_timeout=1.0)
        config = default_config(ROOT)
        pid_path = tmp_path / "inherited-stdout-grandchild.pid"

        def read_child_pid() -> int | None:
            try:
                return int(pid_path.read_text(encoding="ascii").strip())
            except (OSError, ValueError):
                return None

        child = (
            "import os,pathlib,time;"
            f"pathlib.Path({str(pid_path)!r}).write_text(str(os.getpid()),encoding='ascii');"
            "time.sleep(10)"
        )
        parent = (
            "import subprocess,sys;"
            f"subprocess.Popen([sys.executable,'-c',{child!r}],stdout=sys.stdout,stderr=sys.stderr);"
            "print('parent-exit',flush=True)"
        )
        spec = CommandSpec("parent", (sys.executable, "-c", parent), str(tmp_path))
        record = None
        try:
            record, _ = await supervisor.start("streamer", spec, config, 1, "preview")
            await _wait_until(
                lambda: read_child_pid() is not None,
                2.0,
                "grandchild did not publish its pid",
            )
            await _wait_until(
                lambda: record.process is not None and record.process.returncode is not None,
                2.0,
                "direct parent did not exit",
            )
            await _wait_until(
                lambda: record.state in ("succeeded", "failed", "stopped"),
                0.75,
                "record stayed active after its direct parent exited",
            )
            assert record.state == "succeeded"
        finally:
            child_pid = read_child_pid()
            if child_pid is not None:
                try:
                    os.kill(child_pid, signal.SIGTERM)
                except OSError:
                    pass
            if record is not None and record.waiter_task is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(record.waiter_task), timeout=2.0)
                except asyncio.TimeoutError:
                    record.waiter_task.cancel()
                    await asyncio.gather(record.waiter_task, return_exceptions=True)
            await supervisor.shutdown()

    asyncio.run(scenario())


def test_cancelled_start_finishes_spawn_and_stops_exact_run(tmp_path: Path) -> None:
    async def scenario() -> None:
        supervisor = ProcessSupervisor(EventHub(), stop_timeout=1.0)
        config = default_config(ROOT)
        spec = CommandSpec(
            "cancel-start",
            (sys.executable, "-c", "import time; time.sleep(30)"),
            str(tmp_path),
        )
        entered = asyncio.Event()
        release = asyncio.Event()
        original_log = supervisor.log
        start_task = None

        async def blocking_log(slot: str, run_id: str | None, line: str):
            if "started, pid=" in line and not entered.is_set():
                entered.set()
                await release.wait()
            return await original_log(slot, run_id, line)

        supervisor.log = blocking_log  # type: ignore[method-assign]
        try:
            start_task = asyncio.create_task(
                supervisor.start("dashboard", spec, config, 1, "preview")
            )
            await asyncio.wait_for(entered.wait(), timeout=3.0)
            start_task.cancel()
            await asyncio.sleep(0.02)
            start_task.cancel()
            await asyncio.sleep(0.03)
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await start_task
            record = supervisor.record("dashboard")
            assert record is not None
            await _wait_until(
                lambda: record.state == "stopped",
                5.0,
                "double-cancelled start did not stop its exact admitted run",
            )
            assert record.state == "stopped"
            assert record.process is not None and record.process.returncode is not None
            assert supervisor.active_records() == {}
        finally:
            release.set()
            supervisor.log = original_log  # type: ignore[method-assign]
            if start_task is not None and not start_task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(start_task), timeout=5.0)
                except (asyncio.CancelledError, asyncio.TimeoutError):
                    pass
            await supervisor.shutdown()

    asyncio.run(scenario())


def test_cancelled_start_cleanup_does_not_stop_concurrent_same_command_claim(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        supervisor = ProcessSupervisor(EventHub(), stop_timeout=1.0)
        config = default_config(ROOT)
        spec = CommandSpec(
            "cancel-start-reuse",
            (sys.executable, "-c", "import time; time.sleep(30)"),
            str(tmp_path),
        )
        spawn_entered = asyncio.Event()
        release_spawn = asyncio.Event()
        cleanup_entered = asyncio.Event()
        release_cleanup = asyncio.Event()
        cleanup_finished = asyncio.Event()
        original_log = supervisor.log
        original_stop_lifecycle = supervisor._stop_lifecycle
        cancelled_start = None
        concurrent_start = None

        async def blocking_log(slot: str, run_id: str | None, line: str):
            if "started, pid=" in line and not spawn_entered.is_set():
                spawn_entered.set()
                await release_spawn.wait()
            return await original_log(slot, run_id, line)

        async def blocking_stop_lifecycle(record):
            if not cleanup_entered.is_set():
                cleanup_entered.set()
                await release_cleanup.wait()
                try:
                    return await original_stop_lifecycle(record)
                finally:
                    cleanup_finished.set()
            return await original_stop_lifecycle(record)

        supervisor.log = blocking_log  # type: ignore[method-assign]
        supervisor._stop_lifecycle = blocking_stop_lifecycle  # type: ignore[method-assign]
        try:
            cancelled_start = asyncio.create_task(
                supervisor.start("dashboard", spec, config, 1, "preview")
            )
            await asyncio.wait_for(spawn_entered.wait(), timeout=3.0)
            cancelled_start.cancel()
            await asyncio.sleep(0.02)
            cancelled_start.cancel()
            release_spawn.set()
            await asyncio.wait_for(cleanup_entered.wait(), timeout=3.0)

            concurrent_start = asyncio.create_task(
                supervisor.start("dashboard", spec, config, 1, "preview")
            )
            await asyncio.sleep(0.05)
            release_cleanup.set()

            with pytest.raises(asyncio.CancelledError):
                await cancelled_start
            claimed, _ = await asyncio.wait_for(concurrent_start, timeout=5.0)
            await asyncio.wait_for(cleanup_finished.wait(), timeout=5.0)

            assert supervisor.record("dashboard") is claimed
            assert claimed.state in ("starting", "running", "ready")
            assert claimed.process is not None and claimed.process.returncode is None
        finally:
            release_spawn.set()
            release_cleanup.set()
            supervisor.log = original_log  # type: ignore[method-assign]
            supervisor._stop_lifecycle = original_stop_lifecycle  # type: ignore[method-assign]
            for task in (cancelled_start, concurrent_start):
                if task is not None and not task.done():
                    await asyncio.gather(task, return_exceptions=True)
            await supervisor.shutdown()

    asyncio.run(scenario())


def test_cancelled_stop_keeps_shared_stop_lifecycle_alive(tmp_path: Path) -> None:
    async def scenario() -> None:
        supervisor = ProcessSupervisor(EventHub(), stop_timeout=1.0)
        config = default_config(ROOT)
        spec = CommandSpec(
            "cancel-stop",
            (sys.executable, "-c", "import time; time.sleep(30)"),
            str(tmp_path),
        )
        record, _ = await supervisor.start("streamer", spec, config, 1, "preview")
        entered = asyncio.Event()
        release = asyncio.Event()
        original_log = supervisor.log
        stop_task = None

        async def blocking_log(slot: str, run_id: str | None, line: str):
            if line.startswith("stopping ") and not entered.is_set():
                entered.set()
                await release.wait()
            return await original_log(slot, run_id, line)

        supervisor.log = blocking_log  # type: ignore[method-assign]
        try:
            stop_task = asyncio.create_task(supervisor.stop("streamer", record.run_id))
            await asyncio.wait_for(entered.wait(), timeout=2.0)
            stop_task.cancel()
            await asyncio.sleep(0.02)
            stop_task.cancel()
            await asyncio.sleep(0.03)
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await stop_task
            assert record.stop_task is not None
            await asyncio.wait_for(asyncio.shield(record.stop_task), timeout=5.0)
            assert record.stop_task.done()
            assert record.state == "stopped"
            assert record.process is not None and record.process.returncode is not None
            assert supervisor.active_records() == {}
            stopped_again = await supervisor.stop("streamer", record.run_id)
            assert stopped_again is record
        finally:
            release.set()
            supervisor.log = original_log  # type: ignore[method-assign]
            if stop_task is not None and not stop_task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(stop_task), timeout=5.0)
                except (asyncio.CancelledError, asyncio.TimeoutError):
                    pass
            await supervisor.shutdown()

    asyncio.run(scenario())


def test_cancelled_config_commit_keeps_disk_and_memory_in_sync(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
        original_save = controller.store.save
        entered = threading.Event()
        release = threading.Event()
        completed = threading.Event()
        update_task = None
        second_update_task = None

        def blocking_save(config, revision):
            entered.set()
            if not release.wait(timeout=5.0):
                raise TimeoutError("test did not release the blocked config save")
            try:
                return original_save(config, revision)
            finally:
                completed.set()

        controller.store.save = blocking_save  # type: ignore[method-assign]
        try:
            changed = copy.deepcopy(controller.config.to_dict())
            changed["dashboard"]["webPort"] = "9001"
            update_task = asyncio.create_task(
                controller.update_config(controller.revision, changed)
            )
            assert await asyncio.to_thread(entered.wait, 2.0)
            update_task.cancel()
            await asyncio.sleep(0.02)
            update_task.cancel()
            await asyncio.sleep(0.01)

            next_config = copy.deepcopy(controller.config.to_dict())
            next_config["dashboard"]["webPort"] = "9002"
            second_update_task = asyncio.create_task(
                controller.update_config(0, next_config)
            )
            await asyncio.sleep(0.02)
            release.set()

            with pytest.raises(asyncio.CancelledError):
                await update_task
            with pytest.raises(OperatorError) as captured:
                await second_update_task
            assert captured.value.code == "revision_conflict"
            assert await asyncio.to_thread(completed.wait, 2.0)

            stored = controller.store.load()
            assert controller.revision == stored.revision == 1
            assert controller.config.dashboard.web_port == stored.config.dashboard.web_port == 9001
        finally:
            release.set()
            if entered.is_set():
                await asyncio.to_thread(completed.wait, 2.0)
            controller.store.save = original_save  # type: ignore[method-assign]
            if update_task is not None and not update_task.done():
                await asyncio.gather(update_task, return_exceptions=True)
            if second_update_task is not None and not second_update_task.done():
                await asyncio.gather(second_update_task, return_exceptions=True)
            await controller.shutdown()

    asyncio.run(scenario())


def test_gmat_service_refresh_caches_and_coalesces_concurrent_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
        calls = {"health": 0, "version": 0}

        class FakeClient:
            def health(self):
                calls["health"] += 1
                # Keep the first probe in flight long enough for all force
                # callers to queue behind the same single-flight refresh.
                time.sleep(0.05)
                return SimpleNamespace(ready=True, queue_depth=2, generation=4)

            def version(self):
                calls["version"] += 1
                return SimpleNamespace(
                    protocol_version="1",
                    worker_version="worker-test",
                    gmat_release="R2026a",
                    source_revision="same-revision",
                    capabilities=(
                        "health",
                        "version",
                        "future_prediction",
                        "finite_burn",
                    ),
                )

        client = FakeClient()
        controller._gmat_client = lambda gmat=None: client  # type: ignore[method-assign]
        monkeypatch.setattr(
            "cde2.operator.controller._git_revision",
            lambda root: "same-revision",
        )
        try:
            statuses = await asyncio.gather(*(
                controller._refresh_gmat_service(publish=False, force=True)
                for _ in range(6)
            ))
            assert calls == {"health": 1, "version": 1}
            assert {status["checkedAt"] for status in statuses} == {statuses[0]["checkedAt"]}
            assert statuses[0]["ready"] is True
            assert statuses[0]["queueDepth"] == 2
            assert statuses[0]["generation"] == 4

            cached = await controller.gmat_service_status()
            assert calls == {"health": 1, "version": 1}
            assert cached["services"]["gmatBridge"]["checkedAt"] == statuses[0]["checkedAt"]

            controller._gmat_service_refreshed_at -= 2.1
            expired = await controller._refresh_gmat_service(publish=False)
            assert calls == {"health": 2, "version": 2}
            assert expired["endpoint"] == controller.config.gmat.bridge_url

            changed = copy.deepcopy(controller.config.to_dict())
            changed["gmat"]["bridgeUrl"] = "http://127.0.0.1:8792"
            saved = await controller.update_config(controller.revision, changed)
            assert calls == {"health": 3, "version": 3}
            assert saved["services"]["gmatBridge"]["endpoint"] == "http://127.0.0.1:8792"
            assert saved["services"]["gmatBridge"]["checkedAt"]
            assert "capabilities" in saved
        finally:
            await controller.shutdown()

    asyncio.run(scenario())


def test_gmat_service_ready_requires_health_version_source_and_capabilities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def direct_to_thread(function, /, *args, **kwargs):
        # This test exercises readiness classification, not executor behavior.
        # Keeping the fake calls inline also makes it independent from any
        # process-wide executor work left by lifecycle tests running in parallel.
        return function(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", direct_to_thread)

    async def scenario() -> None:
        controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
        current = {
            "health_ready": True,
            "runtime": "R2026a",
            "worker_source": "same-revision",
            "local_source": "same-revision",
            "capabilities": ("health", "version", "future_prediction", "finite_burn"),
        }

        class FakeClient:
            def health(self):
                return SimpleNamespace(
                    ready=current["health_ready"], queue_depth=0, generation=1
                )

            def version(self):
                return SimpleNamespace(
                    protocol_version="1",
                    worker_version="worker-test",
                    gmat_release=current["runtime"],
                    source_revision=current["worker_source"],
                    capabilities=current["capabilities"],
                )

        controller._gmat_client = lambda gmat=None: FakeClient()  # type: ignore[method-assign]
        monkeypatch.setattr(
            "cde2.operator.controller._git_revision",
            lambda root: current["local_source"],
        )
        try:
            healthy = await controller._probe_gmat_service(controller.config.gmat)
            assert healthy["state"] == "online"
            assert healthy["ready"] is True
            assert healthy["sourceDirty"] is False
            assert healthy["localSourceDirty"] is False

            cases = (
                ({"health_ready": False}, "engine_not_ready"),
                ({"runtime": "R2027a"}, "runtime_version_mismatch"),
                ({"worker_source": "other-revision"}, "source_revision_mismatch"),
                ({"local_source": "same-revision-dirty"}, "local_source_dirty"),
                ({"worker_source": "same-revision-dirty"}, "worker_source_dirty"),
                ({"capabilities": ("health", "version")}, "capability_incomplete"),
            )
            baseline = dict(current)
            for changes, expected_code in cases:
                current.clear()
                current.update(baseline)
                current.update(changes)
                status = await controller._probe_gmat_service(controller.config.gmat)
                assert status["state"] == "degraded", expected_code
                assert status["ready"] is False, expected_code
                assert status["code"] == expected_code
        finally:
            await controller.shutdown()

    asyncio.run(scenario())


def test_gmat_service_uses_exact_content_digest_for_dirty_development(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = "d" * 64
    monkeypatch.setenv("CDE2_SOURCE_DIGEST", expected)

    async def scenario() -> None:
        controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
        current_digest = {"value": expected}

        class FakeClient:
            def health(self):
                return SimpleNamespace(ready=True, queue_depth=0, generation=1)

            def version(self):
                return SimpleNamespace(
                    protocol_version="1",
                    worker_version="worker-test",
                    gmat_release="R2026a",
                    source_revision="same-revision-dirty",
                    source_digest=current_digest["value"],
                    capabilities=("health", "version", "future_prediction", "finite_burn"),
                )

        controller._gmat_client = lambda gmat=None: FakeClient()  # type: ignore[method-assign]
        monkeypatch.setattr(
            "cde2.operator.controller._git_revision",
            lambda root: "same-revision-dirty",
        )
        try:
            ready = await controller._probe_gmat_service(controller.config.gmat)
            assert ready["ready"] is True
            assert ready["sourceDigest"] == expected

            current_digest["value"] = "e" * 64
            mismatch = await controller._probe_gmat_service(controller.config.gmat)
            assert mismatch["ready"] is False
            assert mismatch["code"] == "source_digest_mismatch"
        finally:
            await controller.shutdown()

    asyncio.run(scenario())


def test_gmat_service_signature_covers_freshness_and_worker_state() -> None:
    baseline = {
        "state": "online",
        "ready": True,
        "code": None,
        "message": "ready",
        "checkedAt": "2026-08-10T00:00:00Z",
        "endpoint": "http://127.0.0.1:8791",
        "bridgeVersion": "worker-1",
        "runtimeVersion": "R2026a",
        "sourceCommit": "windows-commit",
        "localSourceCommit": "wsl-commit",
        "sourceDirty": False,
        "localSourceDirty": False,
        "capabilities": ["health", "version"],
        "queueDepth": 0,
        "generation": 1,
    }
    variants = {
        "state": "degraded",
        "ready": False,
        "code": "runtime_version_mismatch",
        "message": "not ready",
        "checkedAt": "2026-08-10T00:00:10Z",
        "endpoint": "http://127.0.0.1:8792",
        "bridgeVersion": "worker-2",
        "runtimeVersion": "R2027a",
        "sourceCommit": "other-windows-commit",
        "localSourceCommit": "other-wsl-commit",
        "sourceDirty": True,
        "localSourceDirty": True,
        "capabilities": ["health"],
        "queueDepth": 3,
        "generation": 2,
    }
    signature = _service_signature(baseline)
    for field, value in variants.items():
        changed = dict(baseline)
        changed[field] = value
        assert _service_signature(changed) != signature, field


def test_authenticated_api_shapes_revision_conflict_and_safe_stop(tmp_path: Path) -> None:
    async def scenario() -> None:
        token = "operator-test-token"
        app = create_operator_app(
            ROOT, config_path=tmp_path / "operator-config.json", token=token, workflow_timeout=0.25
        )
        client = TestClient(TestServer(app))
        await client.start_server()
        headers = {AUTH_HEADER: token}
        try:
            response = await client.get("/api/operator/v1/bootstrap")
            assert response.status == 401
            response = await client.get("/api/operator/v1/bootstrap", headers=headers)
            assert response.status == 200
            bootstrap = await response.json()
            assert bootstrap["schemaVersion"] == 3
            assert bootstrap["config"]["runtimeProfile"] == "wsl"
            assert isinstance(bootstrap["previews"]["commands"], list)
            assert {"key", "state", "runId"} <= bootstrap["processes"]["dashboard"].keys()
            assert "jolt_build" in bootstrap["processes"]
            assert "jolt_streamer" in bootstrap["processes"]
            assert bootstrap["operatorInstance"]["id"]

            response = await client.get(
                "/api/operator/v1/services/gmat-bridge", headers=headers
            )
            assert response.status == 200
            service_refresh = await response.json()
            assert set(service_refresh) == {"services", "capabilities"}
            assert "gmatBridge" in service_refresh["services"]
            service_text = repr(service_refresh)
            assert token not in service_text
            assert "tokenFile" not in service_text

            root_page = await client.get("/")
            root_text = await root_page.text()
            assert root_page.status == 200
            assert "sessionStorage.setItem" in root_text and token in root_text
            assert root_page.headers["Cache-Control"] == "no-store"

            invalid = copy.deepcopy(bootstrap["config"])
            invalid["dashboard"]["webPort"] = "not-a-port"
            response = await client.post(
                "/api/operator/v1/preview", headers=headers, json={"config": invalid}
            )
            preview = await response.json()
            assert response.status == 200
            assert any(issue["path"] == "dashboard.webPort" for issue in preview["issues"])

            response = await client.put(
                "/api/operator/v1/config",
                headers=headers,
                json={"revision": bootstrap["revision"], "config": bootstrap["config"]},
            )
            assert response.status == 200
            saved = await response.json()
            response = await client.put(
                "/api/operator/v1/config",
                headers=headers,
                json={"revision": bootstrap["revision"], "config": saved["config"]},
            )
            assert response.status == 409

            # Safety actions are intentionally independent of stale previews.
            response = await client.post(
                "/api/operator/v1/actions",
                headers=headers,
                json={"action": "system.stopAll", "configRevision": -1, "previewHash": "stale"},
            )
            assert response.status == 200
            stopped = await response.json()
            assert stopped["ok"] is True

            response = await client.get("/api/operator/v1/logs", headers=headers)
            logs = await response.json()
            assert {"entries", "nextSeq", "dropped"} <= logs.keys()
        finally:
            await client.close()

    asyncio.run(scenario())


def test_operator_serves_versioned_frontend_from_static_root_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        artifact = tmp_path / "frontend-artifact"
        assets = artifact / "assets"
        assets.mkdir(parents=True)
        (artifact / "index.html").write_text("<html>dashboard build</html>", encoding="utf-8")
        (artifact / "operator.html").write_text(
            "<html><body><p>versioned operator build</p></body></html>",
            encoding="utf-8",
        )
        (assets / "operator-test.js").write_text(
            "globalThis.CDE2_STATIC_TEST = true;",
            encoding="utf-8",
        )
        monkeypatch.setenv("CDE2_STATIC_ROOT", str(artifact))
        token = "static-artifact-token"
        app = create_operator_app(
            ROOT,
            config_path=tmp_path / "config.json",
            token=token,
        )
        assert app[CONTROLLER_KEY].root == ROOT.resolve()
        assert app[STATIC_ROOT_KEY] == artifact.resolve()
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            page = await client.get("/operator.html")
            content = await page.text()
            assert page.status == 200
            assert "versioned operator build" in content
            assert token in content
            asset = await client.get("/static/assets/operator-test.js")
            assert asset.status == 200
            assert "CDE2_STATIC_TEST" in await asset.text()
        finally:
            await client.close()

    asyncio.run(scenario())


def test_operator_rejects_incomplete_static_root_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact = tmp_path / "incomplete-frontend"
    artifact.mkdir()
    (artifact / "index.html").write_text("<html></html>", encoding="utf-8")
    monkeypatch.setenv("CDE2_STATIC_ROOT", str(artifact))
    with pytest.raises(ValueError, match=r"CDE2_STATIC_ROOT.*operator\.html"):
        create_operator_app(ROOT, config_path=tmp_path / "config.json")


def test_websocket_requires_first_frame_token_and_sends_snapshot(tmp_path: Path) -> None:
    async def scenario() -> None:
        token = "ws-token"
        app = create_operator_app(ROOT, config_path=tmp_path / "config.json", token=token)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            socket = await client.ws_connect("/api/operator/v1/events")
            await socket.send_json({"type": "auth", "token": "wrong"})
            message = await socket.receive()
            assert message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING)

            socket = await client.ws_connect("/api/operator/v1/events")
            await socket.send_json({"type": "auth", "token": token, "lastSeq": 0})
            message = await socket.receive(timeout=2)
            assert message.type == WSMsgType.TEXT
            event = message.json()
            assert event["type"] == "snapshot"
            assert "processes" in event["payload"]
            await socket.close()
        finally:
            await client.close()

    asyncio.run(scenario())


def test_operator_shutdown_closes_authenticated_event_websockets(tmp_path: Path) -> None:
    async def scenario() -> None:
        token = "shutdown-websocket-token"
        app = create_operator_app(ROOT, config_path=tmp_path / "config.json", token=token)
        server = TestServer(app, shutdown_timeout=30.0)
        client = TestClient(server)
        socket = None
        close_message = None
        await client.start_server()
        try:
            socket = await client.ws_connect("/api/operator/v1/events")
            await socket.send_json({"type": "auth", "token": token, "lastSeq": 0})
            snapshot = await socket.receive(timeout=2)
            assert snapshot.type == WSMsgType.TEXT
            assert snapshot.json()["type"] == "snapshot"
            assert len(app[operator_app.WEBSOCKETS_KEY]) == 1

            close_message = asyncio.create_task(socket.receive())
            await asyncio.sleep(0)
            await asyncio.wait_for(server.close(), timeout=2.0)
            closed = await asyncio.wait_for(close_message, timeout=1.0)
            assert closed.type == WSMsgType.CLOSE
            assert closed.data == WSCloseCode.GOING_AWAY
            assert socket.close_code == WSCloseCode.GOING_AWAY
            assert not app[operator_app.WEBSOCKETS_KEY]
        finally:
            if close_message is not None and not close_message.done():
                close_message.cancel()
                await asyncio.gather(close_message, return_exceptions=True)
            if socket is not None and not socket.closed:
                await socket.close()
            await client.close()

    asyncio.run(scenario())


def test_static_asset_alias_and_host_origin_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        root = tmp_path / "checkout"
        frontend = root / "frontend"
        assets = frontend / "assets"
        assets.mkdir(parents=True)
        (assets / "operator-test.js").write_text("globalThis.operatorLoaded=true;", encoding="utf-8")
        (frontend / "operator.html").write_text(
            '<!doctype html><html><head></head><body><script src="/static/assets/operator-test.js"></script></body></html>',
            encoding="utf-8",
        )
        (frontend / "index.html").write_text("<!doctype html><html></html>", encoding="utf-8")
        monkeypatch.setenv("CDE2_ARTIFACT_ROOT", str(root))
        monkeypatch.delenv("CDE2_STATIC_ROOT", raising=False)
        app = create_operator_app(root, config_path=tmp_path / "config.json", token="static-token")
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            asset = await client.get("/static/assets/operator-test.js")
            assert asset.status == 200
            assert "operatorLoaded" in await asset.text()
            forbidden = await client.get("/", headers={"Host": "operator.attacker.example"})
            assert forbidden.status == 403
            origin = str(client.make_url("/")).rstrip("/")
            allowed = await client.get("/", headers={"Origin": origin})
            assert allowed.status == 200
            denied = await client.get("/", headers={"Origin": "http://evil.example"})
            assert denied.status == 403
        finally:
            await client.close()

    asyncio.run(scenario())


def test_stale_component_stop_does_not_cancel_starting_workflow(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
        await controller._workflow_lock.acquire()
        controller._workflow_cancel = asyncio.Event()
        try:
            with pytest.raises(OperatorError) as captured:
                await controller.action({
                    "action": "process.stopDashboard",
                    "configRevision": -1,
                    "previewHash": "stale",
                    "runId": "not-an-active-run",
                })
            assert captured.value.code == "run_conflict"
            assert not controller._workflow_cancel.is_set()
        finally:
            controller._workflow_lock.release()
            await controller.shutdown()

    asyncio.run(scenario())


def test_complete_demo_uses_listener_first_order_and_fixed_control_readiness(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
        records: dict[str, SimpleNamespace] = {}
        steps: list[str] = []

        controller._preflight_demo = lambda config, needs: steps.append("preflight")  # type: ignore[method-assign]
        controller.supervisor.record = lambda slot: records.get(slot)  # type: ignore[method-assign]

        async def fake_start(slot, spec, config, params):
            steps.append(f"start:{slot}")
            record = SimpleNamespace(
                slot=slot,
                run_id=f"{slot}-run",
                state="running",
                error=None,
                active_config=config,
            )
            records[slot] = record
            return record, True

        async def fake_mark_ready(slot, run_id):
            steps.append(f"ready:{slot}")
            record = records[slot]
            assert record.run_id == run_id
            record.state = "ready"
            return True

        async def fake_log_ready(record, marker, label, cancel, *, after=0):
            steps.append(f"log:{record.slot}:{marker}")

        async def fake_dashboard_ready(record, cancel):
            steps.append("http:dashboard")

        controller._start = fake_start  # type: ignore[method-assign]
        controller.supervisor.mark_ready = fake_mark_ready  # type: ignore[method-assign]
        controller._wait_for_process_log = fake_log_ready  # type: ignore[method-assign]
        controller._wait_dashboard_ready = fake_dashboard_ready  # type: ignore[method-assign]

        result = await controller._start_demo({})
        assert result["joltStreamerRunId"] == "jolt_streamer-run"
        assert result["dashboardUrl"] == "http://127.0.0.1:8788"
        assert steps == [
            "preflight",
            "start:jolt",
            "log:jolt:Waiting for stream on 127.0.0.1:7780",
            "ready:jolt",
            "start:jolt_streamer",
            "log:jolt_streamer:[rebound_binary_stream] runtime control listening on 127.0.0.1:7779",
            "log:jolt:Client connected.",
            "ready:jolt_streamer",
            "start:dashboard",
            "http:dashboard",
            "ready:dashboard",
            "start:streamer",
            "log:streamer:[rebound_to_jolt] runtime control listening on 127.0.0.1:7778",
            "log:dashboard:[dashboard] CDE2 stream connected:",
            "ready:streamer",
        ]

    asyncio.run(scenario())


def test_complete_demo_failure_rolls_back_only_created_runs_in_reverse_order(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
        records: dict[str, SimpleNamespace] = {}
        stopped: list[str] = []

        controller._preflight_demo = lambda config, needs: None  # type: ignore[method-assign]
        controller.supervisor.record = lambda slot: records.get(slot)  # type: ignore[method-assign]

        async def fake_start(slot, spec, config, params):
            record = SimpleNamespace(
                slot=slot,
                run_id=f"{slot}-run",
                state="running",
                error=None,
                active_config=config,
            )
            records[slot] = record
            return record, True

        async def fake_mark_ready(slot, run_id):
            records[slot].state = "ready"
            return True

        async def fake_log_ready(record, marker, label, cancel, *, after=0):
            if record.slot == "streamer" and "runtime control listening" in marker:
                raise OperatorError(409, "readiness_timeout", "injected JSONL failure")
            return None

        async def fake_dashboard_ready(record, cancel):
            return None

        async def fake_stop(slot, run_id):
            assert records[slot].run_id == run_id
            stopped.append(slot)
            records[slot].state = "stopped"
            return records[slot]

        controller._start = fake_start  # type: ignore[method-assign]
        controller.supervisor.mark_ready = fake_mark_ready  # type: ignore[method-assign]
        controller.supervisor.stop = fake_stop  # type: ignore[method-assign]
        controller._wait_for_process_log = fake_log_ready  # type: ignore[method-assign]
        controller._wait_dashboard_ready = fake_dashboard_ready  # type: ignore[method-assign]

        with pytest.raises(OperatorError) as captured:
            await controller._start_demo({})
        assert captured.value.code == "readiness_timeout"
        assert stopped == ["streamer", "dashboard", "jolt_streamer", "jolt"]

    asyncio.run(scenario())


def test_complete_demo_rejects_unknown_fixed_port_owner_before_starting_any_process(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
        starts: list[str] = []
        controller._require_file = lambda value, field: None  # type: ignore[method-assign]

        def reject_jolt_port(host: str, port: int, field: str) -> None:
            if port == 7780:
                raise OperatorError(
                    409,
                    "port_in_use",
                    "127.0.0.1:7780 is required by the complete demo and is already in use",
                    details={"path": field, "fixedPort": port},
                )

        async def fake_start(slot, spec, config, params):
            starts.append(slot)
            raise AssertionError("preflight must finish before process admission")

        controller._require_fixed_demo_port = reject_jolt_port  # type: ignore[method-assign]
        controller._start = fake_start  # type: ignore[method-assign]
        with pytest.raises(OperatorError) as captured:
            await controller._start_demo({})
        assert captured.value.code == "port_in_use"
        assert captured.value.details["fixedPort"] == 7780
        assert starts == []
        assert controller.supervisor.active_records() == {}

    asyncio.run(scenario())


def test_complete_demo_force_restart_accepts_port_owned_by_same_managed_slot(
    tmp_path: Path,
) -> None:
    controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
    binary = SimpleNamespace(
        state="ready",
        command=CommandSpec(
            kind="old-binary",
            argv=(
                sys.executable,
                "-m",
                "cde2.streams.binary",
                "--control-port",
                "7779",
            ),
            cwd=str(ROOT),
            visible=False,
        ),
    )
    controller.supervisor.record = (  # type: ignore[method-assign]
        lambda slot: binary if slot == "jolt_streamer" else None
    )
    controller._require_file = lambda value, field: None  # type: ignore[method-assign]
    checked: list[int] = []
    controller._require_fixed_demo_port = (  # type: ignore[method-assign]
        lambda host, port, field: checked.append(port)
    )

    controller._preflight_demo(
        controller.factory.demo_config(controller.config),
        {"jolt_streamer": True},
    )
    assert checked == []


def test_reused_complete_demo_stays_attached_until_original_operator_stops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    config_path = root / "state/operator/config-v3.wsl.json"
    state_path = config_path.with_name("operator-instance-v1.json")
    instance_id = "existing-complete-demo"
    fingerprint = _root_fingerprint(root)
    token = "existing-operator-token"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    _write_instance_state(
        state_path,
        {
            "schemaVersion": 1,
            "instanceId": instance_id,
            "rootFingerprint": fingerprint,
            "port": port,
            "pid": os.getpid(),
            "processStartTicks": operator_app._process_start_ticks(os.getpid()),
            "token": token,
            "runId": "a" * 32,
            "sourceDigest": "b" * 64,
            "buildConfig": "Release",
        },
    )
    existing = {
        "completeReady": True,
        "url": f"http://127.0.0.1:{port}/#token={token}",
        "runId": "a" * 32,
        "instanceId": instance_id,
        "rootFingerprint": fingerprint,
        "port": port,
        "token": token,
    }
    monkeypatch.setattr(operator_app, "_existing_operator_status", lambda *args, **kwargs: existing)
    entered = threading.Event()
    real_wait = operator_app._wait_for_existing_operator

    def observed_wait(*args, **kwargs):
        entered.set()
        return real_wait(*args, **kwargs)

    monkeypatch.setattr(operator_app, "_wait_for_existing_operator", observed_wait)
    result: list[int] = []
    attached = threading.Thread(
        target=lambda: result.append(
            operator_app.run_operator(
                root,
                port=port,
                open_browser=False,
                config_path=config_path,
                start_demo=True,
                run_id="c" * 32,
                source_digest="b" * 64,
                build_config="Release",
            )
        ),
        daemon=True,
    )
    attached.start()
    assert entered.wait(timeout=1.0)
    assert attached.is_alive(), "reused start returned instead of remaining attached"
    assert state_path.exists(), "read-only attachment removed the original ownership state"

    state_path.unlink()
    attached.join(timeout=2.0)
    assert not attached.is_alive()
    assert result == [0]
    output = capsys.readouterr().out
    assert "attached read-only to an existing complete demo" in output
    assert "complete demo is ready" in output
    assert "existing complete demo stopped; attachment closed" in output


def test_idle_existing_operator_is_resumed_before_read_only_attachment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    config_path = root / "state/operator/config-v3.wsl.json"
    idle = {
        "completeReady": False,
        "demoIdle": True,
        "processStates": {
            "jolt": "stopped",
            "jolt_streamer": "stopped",
            "dashboard": "stopped",
            "streamer": "stopped",
        },
        "revision": 7,
        "previewHash": "preview-7",
        "url": "http://127.0.0.1:8787/#token=existing-operator-token",
        "runId": "a" * 32,
        "instanceId": "existing-idle-operator",
        "rootFingerprint": _root_fingerprint(root),
        "port": 8787,
        "token": "existing-operator-token",
    }
    ready = {
        **idle,
        "completeReady": True,
        "demoIdle": False,
        "processStates": {
            "jolt": "ready",
            "jolt_streamer": "ready",
            "dashboard": "ready",
            "streamer": "ready",
        },
    }
    resumed: list[dict[str, object]] = []
    monkeypatch.setattr(operator_app, "_existing_operator_status", lambda *args, **kwargs: idle)

    def fake_resume(*args, **kwargs):
        resumed.append(kwargs)
        return ready

    monkeypatch.setattr(operator_app, "_resume_existing_operator_demo", fake_resume)
    monkeypatch.setattr(
        operator_app,
        "_wait_for_existing_operator",
        lambda *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt()),
    )

    result = operator_app.run_operator(
        root,
        port=8787,
        open_browser=False,
        config_path=config_path,
        start_demo=True,
        run_id="c" * 32,
        source_digest="b" * 64,
        build_config="Release",
    )

    assert result == 0
    assert len(resumed) == 1
    assert resumed[0]["existing"] is idle
    output = capsys.readouterr().out
    assert "resumed the complete demo in the existing authenticated Operator" in output
    assert "attached read-only to an existing complete demo" in output


def test_resume_existing_operator_posts_start_demo_and_requires_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    idle = {
        "completeReady": False,
        "demoIdle": True,
        "processStates": {
            "jolt": "stopped",
            "jolt_streamer": "stopped",
            "dashboard": "stopped",
            "streamer": "stopped",
        },
        "revision": 11,
        "previewHash": "preview-11",
        "url": "http://127.0.0.1:8787/#token=secret",
        "runId": "a" * 32,
        "instanceId": "idle-instance",
        "rootFingerprint": _root_fingerprint(root),
        "port": 8787,
        "token": "secret",
    }
    ready = {**idle, "completeReady": True, "demoIdle": False}
    requests: list[dict[str, object]] = []

    def fake_request(url: str, *, token: str, timeout: float, payload=None):
        requests.append({"url": url, "token": token, "timeout": timeout, "payload": payload})
        return {"ok": True, "action": "workflow.startDemo"}

    monkeypatch.setattr(operator_app, "_operator_request", fake_request)
    monkeypatch.setattr(operator_app, "_existing_operator_status", lambda *args, **kwargs: ready)

    result = operator_app._resume_existing_operator_demo(
        root,
        expected_port=8787,
        config_path=root / "state/operator/config-v3.wsl.json",
        expected_source_digest="b" * 64,
        expected_build_config="Release",
        existing=idle,
    )

    assert result is ready
    assert requests == [{
        "url": "http://127.0.0.1:8787/api/operator/v1/actions",
        "token": "secret",
        "timeout": 30.0,
        "payload": {
            "action": "workflow.startDemo",
            "configRevision": 11,
            "previewHash": "preview-11",
        },
    }]


def test_existing_partial_demo_is_not_mutated_by_another_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    partial = {
        "completeReady": False,
        "demoIdle": False,
        "processStates": {
            "jolt": "ready",
            "jolt_streamer": "stopped",
            "dashboard": "stopped",
            "streamer": "stopped",
        },
        "url": "http://127.0.0.1:8787/#token=existing-operator-token",
        "runId": "a" * 32,
        "instanceId": "partial-operator",
        "rootFingerprint": _root_fingerprint(root),
        "port": 8787,
        "token": "existing-operator-token",
    }
    monkeypatch.setattr(operator_app, "_existing_operator_status", lambda *args, **kwargs: partial)
    resume_attempts: list[object] = []
    monkeypatch.setattr(
        operator_app,
        "_resume_existing_operator_demo",
        lambda *args, **kwargs: resume_attempts.append((args, kwargs)),
    )

    result = operator_app.run_operator(
        root,
        port=8787,
        open_browser=False,
        config_path=root / "state/operator/config-v3.wsl.json",
        start_demo=True,
        run_id="c" * 32,
        source_digest="b" * 64,
        build_config="Release",
    )

    assert result == 1
    assert resume_attempts == []
    assert "neither ready nor idle" in capsys.readouterr().err


def test_attached_ctrl_c_detaches_without_stopping_original_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    config_path = root / "state/operator/config-v3.wsl.json"
    existing = {
        "completeReady": True,
        "url": "http://127.0.0.1:8787/#token=existing-operator-token",
        "runId": "a" * 32,
        "instanceId": "existing-complete-demo",
        "rootFingerprint": _root_fingerprint(root),
        "port": 8787,
        "token": "existing-operator-token",
    }
    monkeypatch.setattr(operator_app, "_existing_operator_status", lambda *args, **kwargs: existing)
    monkeypatch.setattr(
        operator_app,
        "_wait_for_existing_operator",
        lambda *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    stop_attempts: list[object] = []
    monkeypatch.setattr(
        operator_app,
        "stop_operator",
        lambda *args, **kwargs: stop_attempts.append((args, kwargs)),
    )

    result = operator_app.run_operator(
        root,
        port=8787,
        open_browser=False,
        config_path=config_path,
        start_demo=True,
        run_id="c" * 32,
        source_digest="b" * 64,
        build_config="Release",
    )

    assert result == 0
    assert stop_attempts == []
    output = capsys.readouterr().out
    assert "Ctrl+C detaches without stopping the existing run" in output
    assert "the existing run was not stopped" in output


def test_authenticated_stop_is_idempotent_when_instance_sidecar_is_absent(
    tmp_path: Path,
) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    assert stop_operator(
        root,
        config_path=root / "temp/operator/config-v2.wsl.json",
    ) == 0


def test_authenticated_stop_refuses_mismatched_identity_then_shuts_down_owned_instance(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        root = tmp_path / "checkout"
        root.mkdir()
        config_path = root / "temp/operator/config-v2.wsl.json"
        token = "owned-operator-token"
        app = create_operator_app(root, config_path=config_path, token=token)
        client = TestClient(TestServer(app))
        await client.start_server()
        port = client.server.port
        assert port is not None
        state_path = config_path.with_name("operator-instance-v1.json")
        identity = app[INSTANCE_KEY]
        state = {
            "schemaVersion": 1,
            "instanceId": "different-instance",
            "rootFingerprint": _root_fingerprint(root),
            "port": port,
            "pid": 0,
            "token": token,
            "runId": "a" * 32,
        }
        try:
            _write_instance_state(state_path, state)
            refused = await asyncio.to_thread(
                stop_operator,
                root,
                expected_port=port,
                config_path=config_path,
            )
            assert refused == 1
            assert not app[SHUTDOWN_KEY].is_set()

            state["instanceId"] = identity["id"]
            _write_instance_state(state_path, state)
            wrong_run = await asyncio.to_thread(
                stop_operator,
                root,
                expected_port=port,
                config_path=config_path,
                expected_run_id="b" * 32,
            )
            assert wrong_run == 1
            assert not app[SHUTDOWN_KEY].is_set()

            stopped = await asyncio.to_thread(
                stop_operator,
                root,
                expected_port=port,
                config_path=config_path,
                expected_run_id="a" * 32,
            )
            assert stopped == 0
            await asyncio.wait_for(app[SHUTDOWN_KEY].wait(), timeout=1.0)
        finally:
            state_path.unlink(missing_ok=True)
            await client.close()

    asyncio.run(scenario())


def test_authenticated_stop_waits_for_verified_operator_sidecar_release(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        root = tmp_path / "checkout"
        root.mkdir()
        config_path = root / "state/operator/config-v3.wsl.json"
        token = "owned-operator-token"
        app = create_operator_app(root, config_path=config_path, token=token)
        client = TestClient(TestServer(app))
        await client.start_server()
        port = client.server.port
        assert port is not None
        state_path = config_path.with_name("operator-instance-v1.json")
        identity = app[INSTANCE_KEY]
        _write_instance_state(
            state_path,
            {
                "schemaVersion": 1,
                "instanceId": identity["id"],
                "rootFingerprint": _root_fingerprint(root),
                "port": port,
                "pid": os.getpid(),
                "processStartTicks": operator_app._process_start_ticks(os.getpid()),
                "token": token,
                "runId": "a" * 32,
            },
        )

        async def release_sidecar_after_shutdown() -> None:
            await asyncio.wait_for(app[SHUTDOWN_KEY].wait(), timeout=1.0)
            await asyncio.sleep(0.1)
            state_path.unlink()

        release = asyncio.create_task(release_sidecar_after_shutdown())
        started = time.monotonic()
        try:
            stopped = await asyncio.to_thread(
                stop_operator,
                root,
                expected_port=port,
                config_path=config_path,
                timeout=2.0,
            )
            elapsed = time.monotonic() - started
            assert stopped == 0
            assert elapsed >= 0.08
            assert not state_path.exists()
            await release
        finally:
            state_path.unlink(missing_ok=True)
            if not release.done():
                release.cancel()
                await asyncio.gather(release, return_exceptions=True)
            await client.close()

    asyncio.run(scenario())


def test_authenticated_stop_removes_dead_valid_sidecar_idempotently(tmp_path: Path) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    config_path = root / "temp/operator/config-v2.wsl.json"
    state_path = config_path.with_name("operator-instance-v1.json")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    state = {
        "schemaVersion": 1,
        "instanceId": "dead-instance",
        "rootFingerprint": _root_fingerprint(root),
        "port": port,
        "pid": 0,
        "token": "dead-token-value",
        "runId": "c" * 32,
    }
    _write_instance_state(state_path, state)
    assert stop_operator(root, expected_port=port, config_path=config_path) == 0
    assert not state_path.exists()
    assert stop_operator(root, expected_port=port, config_path=config_path) == 0


def test_stop_all_reports_unstopped_process_and_shutdown_closes_admission(tmp_path: Path) -> None:
    async def scenario() -> None:
        controller = OperatorController(ROOT, config_path=tmp_path / "config.json")
        spec = CommandSpec(
            "test-dashboard",
            (sys.executable, "-c", "import time; time.sleep(30)"),
            str(tmp_path),
        )
        record, _ = await controller.supervisor.start(
            "dashboard", spec, controller.config, controller.revision, "test-preview"
        )
        original_stop_slot = controller.supervisor.stop_slot

        async def failing_stop(slot: str):
            if slot == "dashboard":
                raise OSError("injected stop failure")
            return await original_stop_slot(slot)

        controller.supervisor.stop_slot = failing_stop  # type: ignore[method-assign]
        try:
            with pytest.raises(OperatorError) as captured:
                await controller.action({"action": "system.stopAll"})
            assert captured.value.code == "stop_failed"
            assert record.state in ("running", "ready")
        finally:
            controller.supervisor.stop_slot = original_stop_slot  # type: ignore[method-assign]
            await controller.supervisor.stop("dashboard", record.run_id)

        await controller.supervisor.begin_shutdown()
        with pytest.raises(SupervisorError):
            await controller.supervisor.start(
                "dashboard", spec, controller.config, controller.revision, "test-preview"
            )
        await controller.shutdown()

    asyncio.run(scenario())


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
