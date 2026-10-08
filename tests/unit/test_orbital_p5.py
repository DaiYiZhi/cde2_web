"""Dependency graph admission is about equations, never distance."""
import copy

from cde2.maneuvers.groups import dependencies
from cde2.maneuvers.model import parse_plan
from tests.unit.test_native_maneuvers import definition


def plan(body, reference):
    raw = copy.deepcopy(definition())
    raw['body_id'] = body
    raw['segments'][0]['direction'] = {'mode': 'frame', 'frame': 'RTN',
                                     'reference_body_id': reference, 'vector': [0, 1, 0]}
    return parse_plan(raw)


def test_rail_sources_do_not_join_dynamic_groups():
    assert dependencies(['c', 'a', 'b'], [plan('a', 'earth'), plan('b', 'earth')], ['earth']) == (('a',), ('b',), ('c',))


def test_dynamic_references_are_transitive_and_stably_sorted():
    assert dependencies(['d', 'c', 'b', 'a'], [plan('a', 'c'), plan('b', 'c')]) == (('a', 'b', 'c'), ('d',))
    assert dependencies(['a', 'b'], [plan('a', 'b'), plan('b', 'a')]) == (('a', 'b'),)
    # Dynamic resolution wins, as it does in FlightDynamics/NativePlan.
    assert dependencies(['a', 'b'], [plan('a', 'b')], ['b']) == (('a', 'b'),)


def test_unknown_and_gravitational_dependencies_remain_together():
    assert dependencies(['b', 'a'], [plan('a', 'unknown')]) == (('a', 'b'),)
    assert dependencies(['b', 'a'], [], independent=False) == (('a', 'b'),)
    assert dependencies(['b', 'a'], [plan('unknown', 'a')]) == (('a', 'b'),)


def test_group_admission_has_a_bound():
    ids = [str(i) for i in range(257)]
    assert dependencies(ids, []) == (tuple(sorted(ids)),)
