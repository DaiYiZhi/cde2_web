"""Heap ownership must include external strings without inventing strong roots."""
import importlib
import json
from pathlib import Path

import pytest


def fixture(path, node_count=9):
    types = ['hidden', 'array', 'string', 'object', 'code', 'closure', 'regexp',
             'number', 'native', 'synthetic', 'concatenated string', 'sliced string']
    edge_types = ['context', 'element', 'property', 'internal', 'hidden', 'shortcut', 'weak']
    strings = ['', 'root', 'Window', '__rail', 'Object', 'rows', 'request',
               'path_sha_input', 'M 1 2 L 3 4', 'system / ExternalStringData', 'backing_store']
    # root -> Window -> observer -> rows -> completed row -> path -> native storage.
    # A second row has only a weak root. It must not gain a strong retaining path.
    specs = [('synthetic', 1, 0, 2), ('object', 2, 20, 1), ('object', 4, 20, 1),
             ('object', 4, 20, 1), ('object', 4, 20, 1), ('string', 8, 12, 1),
             ('native', 9, 4096, 0), ('object', 4, 20, 1), ('string', 8, 12, 0)]
    nodes = [v for i, (kind, name, size, edges) in enumerate(specs)
             for v in (types.index(kind), name, i*2+1, size, edges, 0)]
    links = [('shortcut', 2, 1), ('weak', 2, 7), ('property', 3, 2),
             ('property', 5, 3), ('property', 6, 4), ('property', 7, 5),
             ('internal', 10, 6), ('property', 7, 8)]
    edges = [v for kind, name, target in links for v in (edge_types.index(kind), name, target*6)]
    header = {'snapshot': {'meta': {
        'node_fields': ['type', 'name', 'id', 'self_size', 'edge_count', 'detachedness'],
        'node_types': [types, 'string', 'number', 'number', 'number', 'number'],
        'edge_fields': ['type', 'name_or_index', 'to_node'],
        'edge_types': [edge_types, 'string_or_number', 'node']},
        'node_count': node_count, 'edge_count': len(links)}}
    path.write_text(json.dumps(header)[:-1]+',\n"nodes":'+json.dumps(nodes)+
                    ',\n"edges":'+json.dumps(edges)+',\n"strings":'+json.dumps(strings)+'}', encoding='utf-8')
    return path


@pytest.mark.parametrize('chunk_size', [31, 8*1024**2])
def test_streamed_heap_tracks_external_storage_and_preserves_weak_roots(tmp_path, monkeypatch, chunk_size):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/'tools/benchmarks'))
    module = importlib.import_module('orbital_heap_snapshot')
    monkeypatch.setattr(module, 'READ_SIZE', chunk_size)
    source = fixture(tmp_path/'snapshot with spaces 星历.heapsnapshot')
    before = source.read_bytes()
    result = module.summarize(source, tmp_path)
    assert source.read_bytes() == before
    assert result['nodes'] == 9 and result['edges'] == 8
    assert result['historical_path_string_graph'] == {
        'roots': 2, 'string_nodes': 2, 'string_self_bytes': 24,
        'external_backing_nodes': 1, 'external_backing_self_bytes': 4096,
        'reachable_self_bytes_may_share': 4120}
    paths = [item for item in result['owner_examples'] if item['property'] == 'path_sha_input']
    assert [edge['edge'] for edge in paths[0]['root_path']] == ['Window', '__rail', 'rows', 'request']
    assert paths[0]['reachable_without_weak_edge']
    assert not paths[1]['reachable_without_weak_edge'] and paths[1]['root_path'] == []


def test_streamed_heap_rejects_truncated_node_table(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]/'tools/benchmarks'))
    module = importlib.import_module('orbital_heap_snapshot')
    source = fixture(tmp_path/'truncated.heapsnapshot', node_count=10)
    with pytest.raises(ValueError, match='nodes: expected 60 entries, found 54'):
        module.summarize(source, tmp_path)
