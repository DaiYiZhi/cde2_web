"""Delivery measurement must retain entity counts and original time coverage."""
import importlib
import copy
import json
from pathlib import Path
import struct

import pytest


@pytest.fixture
def module(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/"tools/benchmarks"))
    return importlib.import_module("orbital_long_horizon_multi")


def payload():
    header = json.dumps({"trajectory_id":"test", "t0":10, "horizon":20, "dt":20,
                         "trails":[{"id":"a", "idx":0, "offset":0, "count":2},
                                   {"id":"b", "idx":1, "offset":2, "count":2}]}).encode()
    offset = ((16+len(header)+7)//8)*8
    return struct.pack("<8sII", b"CDE2FT1\0", len(header), offset)+header+b"\0"*(offset-16-len(header))+struct.pack("<16d",*(
        [10,1,2,3,30,4,5,6]+[10,7,8,9,30,10,11,12]))


def test_actual_binary_counts_and_endpoints(module):
    value = module.binary_info(payload())
    assert value["bytes"] == len(payload())
    assert [t["id"] for t in value["trails"]] == ["a", "b"]
    assert [(t["first"],t["last"],t["count"]) for t in value["trails"]] == [(10,30,2)]*2


@pytest.mark.parametrize("damage", ["truncate", "magic", "offset"])
def test_invalid_payload_is_not_completed_delivery(module, damage):
    raw = bytearray(payload())
    if damage == "truncate": raw = raw[:-8]
    elif damage == "magic": raw[0] = 0
    else: struct.pack_into("<I",raw,12,0)
    with pytest.raises(ValueError): module.binary_info(raw)


def test_oversized_multi_case_is_kept_as_rejection_not_downsampled(module):
    case = next(c for c in module.CASES if c.get("expect_budget_rejection"))
    assert (28+case["ships"])*case["samples"] > 262144
    assert case["preview_samples"] == 8192


@pytest.fixture
def report(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/"tools/benchmarks"))
    return importlib.import_module("orbital_long_horizon_multi_report")


def preview_evidence():
    request = {"request_id":"r", "samples":2, "horizon_s":20}
    descriptor = {"generation":"g", "body_ids":["a","b"], "coverage":[10,30]}
    rows = [dict(request_id="r", ok=True, points=2, coverage=[10,30],
                 trajectory=dict(descriptor,kind="chunk",sequence=0,start_index=0)),
            dict(request_id="r", ok=True, complete=True, begin=99,
                 trajectory=dict(descriptor,kind="final",sequence=1,total_points=2))]
    return request, rows


def test_report_requires_whole_original_request(report):
    request, rows = preview_evidence()
    assert report.validate_preview(request,rows,2,10)["complete"]


@pytest.mark.parametrize("damage", ["missing", "clipped", "mixed", "duplicate", "omitted_body"])
def test_report_does_not_promote_partial_or_mixed_delivery(report, damage):
    request, rows = preview_evidence()
    if damage == "missing": rows.pop()
    elif damage == "clipped": rows[-1]["trajectory"]["coverage"]=[10,29]
    elif damage == "mixed": rows[-1]["trajectory"]["generation"]="new"
    elif damage == "duplicate": rows.insert(1,copy.deepcopy(rows[0]))
    else: rows[0]["trajectory"]["body_ids"]=["a"]
    assert not report.validate_preview(request,rows,2,10)["complete"]
