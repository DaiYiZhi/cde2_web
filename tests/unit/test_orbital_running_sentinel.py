"""Regression for observing a process after cancellation closed its handle."""
import importlib
import multiprocessing
from pathlib import Path
import weakref


class Worker:
    def __init__(self):
        self.process = multiprocessing.get_context('spawn').Process(target=abs, args=(-1,))
        self.generation = 1
        self.closed = False


def observer(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/'tools/benchmarks'))
    return importlib.import_module('orbital_running_sentinel').observed_worker


def test_observer_survives_real_process_close_without_retaining_worker(monkeypatch):
    observe = observer(monkeypatch)
    pids = weakref.WeakKeyDictionary()
    worker = Worker()
    worker.process.start()
    worker.process.join(10)
    assert worker.process.exitcode == 0
    before = observe(worker, pids)
    assert before['pid'] > 0
    worker.process.close()
    worker.closed = True
    assert observe(worker, pids) == {**before, 'closed': True}
    reference = weakref.ref(worker)
    del worker
    assert reference() is None and not pids


def test_first_observation_after_close_reports_unknown_pid(monkeypatch):
    observe = observer(monkeypatch)
    worker = Worker()
    worker.process.close()
    worker.closed = True
    assert observe(worker, weakref.WeakKeyDictionary()) == {'pid': None, 'generation': 1, 'closed': True}
    assert observe(None, weakref.WeakKeyDictionary()) is None
