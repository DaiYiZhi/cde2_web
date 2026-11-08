"""Missing, clipped or mixed output must never count as a completed month."""
import copy
import importlib
import json
from pathlib import Path
import struct

import pytest


@pytest.fixture
def module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/"tools/benchmarks"))
    return importlib.import_module("orbital_long_horizon_l1")


def chunk():
    return {"request_id": "r", "ok": True,
            "trajectory": {"kind": "chunk", "sequence": 0, "generation": "g", "start_index": 0, "body_ids": ["ship"]},
            "preview": {"times_s": [0, 10], "tracks_m": {"ship": [[1, 0, 0], [0, 1, 0]]}}}


def terminal():
    return {"request_id": "r", "ok": True,
            "trajectory": {"kind": "final", "sequence": 1, "generation": "g", "body_ids": ["ship"],
                           "total_points": 2, "coverage": [0, 10]},
            "preview": {"complete": True, "coverage_end_s": 10}}


def test_contiguous_complete_output(module):
    summary = module.PreviewSummary("r", ["ship"], 2, 0, 10)
    summary.add(chunk())
    summary.add(terminal())
    assert summary.done and summary.count == 2
    with pytest.raises(ValueError):
        summary.add(terminal())


@pytest.mark.parametrize("alter", ["sequence", "body", "generation", "clipped", "count"])
def test_terminal_cannot_hide_incomplete_or_mixed_output(module, alter):
    summary = module.PreviewSummary("r", ["ship"], 2, 0, 10)
    summary.add(chunk())
    end = terminal()
    if alter == "sequence":
        end["trajectory"]["sequence"] = 2
    elif alter == "body":
        end["trajectory"]["body_ids"] = ["earth"]
    elif alter == "generation":
        end["trajectory"]["generation"] = "new"
    elif alter == "clipped":
        end["preview"]["coverage_end_s"] = 9
    else:
        end["trajectory"]["total_points"] = 1
    with pytest.raises(ValueError):
        summary.add(end)
    assert not summary.done


def test_duplicate_chunk_cannot_fill_missing_coverage(module):
    summary = module.PreviewSummary("r", ["ship"], 4, 0, 20)
    summary.add(chunk())
    duplicate = copy.deepcopy(chunk())
    duplicate["trajectory"]["sequence"] = 1
    with pytest.raises(ValueError):
        summary.add(duplicate)


def binary(end=10, coordinate=1):
    header = json.dumps({"t0": 0, "horizon": end, "trails": [{"id": "ship", "offset": 0, "count": 2}]}).encode()
    return struct.pack("<8sII", b"CDE2FT1\0", len(header), 16+len(header))+header+struct.pack(
        "<8d", 0, coordinate, 0, 0, end, 0, 1, 0)


def test_binary_requires_original_requested_end(module):
    assert module.future_summary(binary(), ["ship"], 2, 0, 10)["points"] == 2
    with pytest.raises(ValueError):
        module.future_summary(binary(end=9), ["ship"], 2, 0, 10)


@pytest.mark.parametrize("damage", ["truncated", "nonfinite", "wrong_body"])
def test_binary_failure_is_not_a_latency_sample(module, damage):
    data = binary(coordinate=float("nan") if damage == "nonfinite" else 1)
    if damage == "truncated":
        data = data[:-1]
    with pytest.raises(ValueError):
        module.future_summary(data, ["other"] if damage == "wrong_body" else ["ship"], 2, 0, 10)
