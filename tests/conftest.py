"""Native maneuver acceptance cannot pass through pytest skip behavior."""

import pytest


MANDATORY_MANEUVER_SUITES = {"test_native_maneuvers.py", "test_maneuver_runtime.py", "test_live_jolt_stream.py"}


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None:
        return
    skipped = [report for report in reporter.stats.get("skipped", ())
               if report.nodeid.split("::", 1)[0].replace("\\", "/").rsplit("/", 1)[-1] in MANDATORY_MANEUVER_SUITES]
    if skipped:
        reporter.write_sep("!", "Native maneuver acceptance was skipped; this is a failed gate")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
