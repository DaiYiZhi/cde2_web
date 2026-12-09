import os
import subprocess
import sys
import uuid

import pytest

from cde2.operator.ownership import ChildRuns
from cde2.operator.supervisor import LogBuffer


def test_logs_tail_and_explicit_cursor_with_interleaved_runs():
    logs = LogBuffer(per_run_lines=10)
    for i in range(1, 25):
        logs.append(i, "streamer", str(i % 2), str(i))
    assert [e["seq"] for e in logs.query(limit=2)[0]] == [23, 24]
    assert [e["seq"] for e in logs.query(after=0, limit=2)[0]] == [5, 6]
    assert [e["seq"] for e in logs.query(limit=2, run_id="1")[0]] == [21, 23]


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process birth identity")
def test_only_reaps_launches_of_a_dead_owner(tmp_path):
    journal = ChildRuns(tmp_path)
    row = journal.prepare(uuid.uuid4().hex, "streamer")
    argv = [sys.executable, "-c", "import time; time.sleep(30)"]
    with subprocess.Popen(argv, env=journal.environment(row["run"]), start_new_session=True) as owned, \
         subprocess.Popen(argv, start_new_session=True) as unrelated:
        try:
            journal.started(row, owned.pid)
            journal.recover()
            assert owned.poll() is None
            row["owner_ticks"] -= 1
            journal._write(row)
            journal.recover()
            assert owned.wait(timeout=3) != 0 and unrelated.poll() is None
            journal.recover()
        finally:
            if owned.poll() is None:
                owned.terminate()
            unrelated.terminate()
