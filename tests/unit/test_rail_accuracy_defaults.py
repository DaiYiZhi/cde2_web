"""New generation selects the accuracy preset; saved legacy policies survive."""
import dataclasses
import importlib
import asyncio

import pytest

from cde2.operator.commands import CommandFactory
from cde2.operator.models import default_config, parse_config
from tests._support import REPO_ROOT
from tools.ephemeris.create_solar_system_from_spice import parse_args


def test_new_operator_and_cli_emit_explicit_120_second_hermite():
    config = default_config(REPO_ROOT)
    args = parse_args([])
    assert config.ephemeris.rail_interpolation == args.rail_interpolation == "hermite-v1"
    assert config.ephemeris.sample_dt_hours * 3600 == args.sample_dt_hours * 3600 == 120
    command = CommandFactory(REPO_ROOT).ephemeris(config)
    assert command.argv[command.argv.index("--rail-interpolation") + 1] == "hermite-v1"
    assert float(command.argv[command.argv.index("--sample-dt-hours") + 1]) * 3600 == pytest.approx(120)


def test_saved_legacy_configuration_is_not_reinterpreted_or_densified():
    saved = default_config(REPO_ROOT).to_dict()
    saved["ephemeris"].pop("railInterpolation")
    saved["ephemeris"]["sampleDtHours"] = "1"
    config, issues = parse_config(saved, REPO_ROOT)
    assert not issues
    assert config.ephemeris.rail_interpolation == "linear-v1"
    assert config.ephemeris.sample_dt_hours == 1
    assert parse_config(config.to_dict(), REPO_ROOT)[0] == config
    saved["ephemeris"].pop("sampleDtHours")
    partial, issues = parse_config(saved, REPO_ROOT)
    assert not issues and partial.ephemeris.sample_dt_hours == 1
    accurate = dataclasses.replace(config, ephemeris=dataclasses.replace(
        config.ephemeris, rail_interpolation="hermite-v1", sample_dt_hours=120 / 3600))
    assert parse_config(accurate.to_dict(), REPO_ROOT)[0] == accurate
    explicit = parse_args(["--rail-interpolation", "linear-v1", "--sample-dt-hours", "1"])
    assert explicit.rail_interpolation == "linear-v1" and explicit.sample_dt_hours == 1


@pytest.mark.parametrize("legacy,start,dt", [(True, 0., 10.), (False, 0., 10.),
                                             (False, 1e12, 10.1)])
def test_actual_file_validator_matches_scalar_at_knots_reverse_and_short_tail(tmp_path, monkeypatch, legacy, start, dt):
    import numpy as np
    from cde2.streams.rail_table import RailTable
    from tests.unit.test_orbital_p4 import fixture
    monkeypatch.syspath_prepend(str(REPO_ROOT / "tools/benchmarks"))
    validator = importlib.import_module("orbital_rail_accuracy")
    table = RailTable(fixture(tmp_path / "rail.trk", legacy=legacy, start=start, dt=dt))
    try:
        times = np.asarray([start+17., start+dt, start, start+1.25, start+16.,
                            np.nextafter(start+dt, start), np.nextafter(start+dt, start+17.)])
        expected = np.asarray([table.sample(t)[0] for t in times])
        assert np.array_equal(validator.stored_states(table, times, 0), expected)
        if not legacy:
            with pytest.raises(ValueError, match="coverage"):
                validator.stored_states(table, [start-1, start+18], 0)
    finally:
        table.close()


@pytest.mark.parametrize("horizon,expected", [(8., 8.), (3600., 17.)])
def test_replacing_current_rail_preserves_timing_and_prediction_workload(tmp_path, monkeypatch, horizon, expected):
    from tests.unit.test_orbital_p4 import operator_candidate
    controller, source, destination = operator_candidate(tmp_path, monkeypatch)
    controller.config = dataclasses.replace(controller.config,
        runtime=dataclasses.replace(controller.config.runtime, time_scale=3600, output_fps=30),
        streamer=dataclasses.replace(controller.config.streamer, source="rails", time_scale=3600, dt_out=120,
            future=dataclasses.replace(controller.config.streamer.future, horizon=horizon,
                                       samples=1024, every=2, workers=4, max_points=8192)),
        jolt=dataclasses.replace(controller.config.jolt, time_scale=3600))
    before = controller.config
    controller.store.save(before, controller.revision)
    asyncio.run(controller._use_ephemeris_output(rails=True))
    assert destination.read_bytes() == source.read_bytes()
    assert controller.config.runtime == before.runtime
    assert controller.config.streamer.dt_out == 120
    assert controller.config.streamer.time_scale == controller.config.jolt.time_scale == 3600
    assert controller.config.streamer.future == dataclasses.replace(before.streamer.future, horizon=expected)
    assert controller.config.streamer.t_end == controller.config.jolt.duration == 17
    assert controller.store.load().config == controller.config
