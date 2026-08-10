"""API and run-id lifecycle tests for the local operator backend."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import os
import signal
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from cde2_operator.app import AUTH_HEADER, create_operator_app
from cde2_operator.commands import CommandSpec
from cde2_operator.controller import OperatorController, OperatorError, _service_signature
from cde2_operator.events import EventHub
from cde2_operator.models import default_config
from cde2_operator.supervisor import ProcessSupervisor, RunConflict, SupervisorError


ROOT = Path(__file__).resolve().parent


async def _wait_until(predicate, timeout: float, message: str) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(message)
        await asyncio.sleep(0.02)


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
            "cde2_operator.controller._git_revision",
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
            "cde2_operator.controller._git_revision",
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
            assert bootstrap["schemaVersion"] == 2
            assert bootstrap["config"]["runtimeProfile"] == "wsl"
            assert isinstance(bootstrap["previews"]["commands"], list)
            assert {"key", "state", "runId"} <= bootstrap["processes"]["dashboard"].keys()
            assert "jolt_build" in bootstrap["processes"]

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


def test_static_asset_alias_and_host_origin_guard(tmp_path: Path) -> None:
    async def scenario() -> None:
        root = tmp_path / "checkout"
        assets = root / "static" / "assets"
        assets.mkdir(parents=True)
        (assets / "operator-test.js").write_text("globalThis.operatorLoaded=true;", encoding="utf-8")
        (root / "static" / "operator.html").write_text(
            '<!doctype html><html><head></head><body><script src="/static/assets/operator-test.js"></script></body></html>',
            encoding="utf-8",
        )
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
