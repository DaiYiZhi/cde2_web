"""Bounded-memory offline reader for large Chromium heap snapshots.

Numeric tables are streamed to temporary native files and memory-mapped. Raw
snapshots are never changed. Only NumPy and the standard library are needed.
"""
from array import array
from collections import Counter, deque
import json
from pathlib import Path
import sys
import tempfile
import numpy as np

READ_SIZE = 8*1024**2


class Reader:
    def __init__(self, path):
        self.file = Path(path).open('rb')
        self.buffer = b''
        # CDP's streamed .heapsnapshot format puts metadata on the first line.
        try:
            header = self.file.readline()
            self.header = json.loads(header.rstrip().rstrip(b',') + b'}')['snapshot']
        except Exception:
            self.file.close()
            raise

    def find(self, marker):
        while marker not in self.buffer:
            chunk = self.file.read(READ_SIZE)
            if not chunk: raise ValueError('Missing '+str(marker))
            self.buffer = self.buffer[-len(marker):]+chunk
        _, self.buffer = self.buffer.split(marker, 1)

    def numbers(self, name, target, expected):
        self.find(('"'+name+'":[').encode())
        count = 0
        with target.open('wb') as out:
            while True:
                end = self.buffer.find(b']')
                cut = end if end >= 0 else self.buffer.rfind(b',')
                if cut >= 0:
                    data = self.buffer[:cut].strip().rstrip(b',')
                    if data:
                        values = np.fromstring(data.decode('ascii'), dtype=np.int64, sep=',')
                        values.tofile(out); count += len(values)
                    self.buffer = self.buffer[cut+1:]
                    if end >= 0: break
                chunk = self.file.read(READ_SIZE)
                if not chunk: raise ValueError('Truncated numeric array')
                self.buffer += chunk
        if count != expected:
            raise ValueError(f'{name}: expected {expected} entries, found {count}')
        return np.memmap(target, dtype=np.int64, mode='r')

    def strings(self):
        self.find(b'"strings":')
        tail = (self.buffer+self.file.read()).decode('utf8')
        values, end = json.JSONDecoder().raw_decode(tail.lstrip())
        if tail.lstrip()[end:].strip() != '}':
            raise ValueError('Unexpected data after snapshot strings')
        return values


def summarize(path, scratch):
    source = Reader(path)
    meta = source.header['meta']
    ni = {key:i for i,key in enumerate(meta['node_fields'])}
    ei = {key:i for i,key in enumerate(meta['edge_fields'])}
    nw, ew = len(ni), len(ei)
    count, edge_count = source.header['node_count'], source.header['edge_count']
    try:
        raw_nodes = source.numbers('nodes', scratch/'nodes.bin', count*nw)
        raw_edges = source.numbers('edges', scratch/'edges.bin', edge_count*ew)
        strings = source.strings()
    finally:
        source.file.close()
    print(json.dumps({'phase':'parsed','nodes':count,'edges':edge_count}),flush=True)
    nodes, edges = raw_nodes.reshape((-1,nw)), raw_edges.reshape((-1,ew))
    types, etypes = meta['node_types'][ni['type']], meta['edge_types'][ei['type']]
    starts = np.empty(count+1, dtype=np.int64); starts[0] = 0
    np.cumsum(nodes[:,ni['edge_count']], out=starts[1:])
    if starts[-1] != edge_count:
        raise ValueError('Node edge counts disagree with the edge table')
    n = memoryview(raw_nodes).cast('B').cast('q')
    e = memoryview(raw_edges).cast('B').cast('q')
    s = memoryview(starts).cast('B').cast('q')
    weak = etypes.index('weak')
    parents, parent_edges = array('i', [-1])*count, array('q', [-1])*count
    parents[0] = 0; queue = deque([0]); processed = 0
    while queue:
        owner = queue.popleft()
        processed += 1
        if processed % 2000000 == 0: print(json.dumps({'phase':'roots','processed':processed}),flush=True)
        for edge in range(s[owner],s[owner+1]):
            at = edge*ew
            if e[at+ei['type']] == weak: continue
            target = e[at+ei['to_node']]//nw
            if parents[target] == -1:
                parents[target], parent_edges[target] = owner, edge
                queue.append(target)
    def label(index): return strings[n[index*nw+ni['name']]]
    def describe(index):
        name = label(index)
        return {'index':index,'id':n[index*nw+ni['id']], 'type':types[n[index*nw+ni['type']]],
            'name':name[:120], 'name_chars':len(name),'self_bytes':n[index*nw+ni['self_size']]}
    def edge_label(edge):
        at=edge*ew; kind=etypes[e[at+ei['type']]]; name=e[at+ei['name_or_index']]
        return kind, str(name) if kind in ('hidden','element') else strings[name]
    def root_path(index):
        result=[]
        for _ in range(40):
            if index == 0 or parents[index] < 0: break
            parent, edge = parents[index],parent_edges[index]
            kind,name = edge_label(edge)
            result.append({'owner':describe(parent),'edge_type':kind,'edge':name[:180]})
            index = parent
        return list(reversed(result))
    selected = ['__rail','displayPreview','previousDisplayPreview','trajectory_chunks',
        'tracks_m','velocities_m_s','path_sha_input']
    owners, property_counts, path_roots = [],{},set()
    string_ids={name:i for i,name in enumerate(strings) if name in selected}
    for name, string_id in string_ids.items():
        positions=np.flatnonzero((edges[:,ei['name_or_index']]==string_id)
            & np.isin(edges[:,ei['type']], [etypes.index('property'),etypes.index('context')]))
        property_counts[name]=len(positions)
        if name=='path_sha_input': path_roots.update(int(edges[i,ei['to_node']]//nw) for i in positions)
        for edge in positions[:3]:
            owner=int(np.searchsorted(starts,edge,side='right')-1)
            target=int(edges[edge,ei['to_node']]//nw)
            owners.append({'property':name,'owner':describe(owner),'target':describe(target),
                'reachable_without_weak_edge':parents[owner] >= 0,'root_path':root_path(owner)})
    string_types={i for i,t in enumerate(types) if 'string' in t}
    seen, backing, stack=set(),set(),list(path_roots)
    while stack:
        index=stack.pop()
        if index in seen or n[index*nw+ni['type']] not in string_types: continue
        seen.add(index)
        for edge in range(s[index],s[index+1]):
            at=edge*ew
            if e[at+ei['type']] != weak:
                target=e[at+ei['to_node']]//nw
                if n[target*nw+ni['type']] in string_types:
                    stack.append(target)
                elif label(target) == 'system / ExternalStringData':
                    backing.add(target)
    native_names=nodes[nodes[:,ni['type']]==types.index('native'),ni['name']]
    names, totals=np.unique(native_names,return_counts=True)
    native_top=sorted(zip(totals.tolist(),names.tolist()),reverse=True)[:20]
    sizes=nodes[:,ni['self_size']]
    largest=np.argpartition(sizes,-min(8,count))[-min(8,count):]
    largest=sorted(largest,key=lambda i: int(sizes[i]),reverse=True)
    native_indexes=np.flatnonzero(nodes[:,ni['type']]==types.index('native'))
    dom_tags=Counter()
    detached=[]
    for index in native_indexes:
        index=int(index); name=label(index)
        if name.startswith('<'):
            dom_tags[name[1:].split(' ',1)[0].split('>',1)[0]] += 1
            if n[index*nw+ni['detachedness']] == 2:
                detached.append(index)
    # Include representative trajectory owners, not only large individual nodes.
    number_indexes=np.flatnonzero(nodes[:,ni['type']]==types.index('number'))
    number_examples=[int(number_indexes[i]) for i in np.linspace(0,len(number_indexes)-1,3,dtype=int)] if len(number_indexes) else []
    result={'path':str(path),'nodes':count,'edges':edge_count,'self_bytes_total':int(np.sum(sizes)),
        'named_property_counts':property_counts,'owner_examples':owners,
        'historical_path_string_graph':{'roots':len(path_roots),'string_nodes':len(seen),
            'string_self_bytes':sum(n[i*nw+ni['self_size']] for i in seen),
            'external_backing_nodes':len(backing),
            'external_backing_self_bytes':sum(n[i*nw+ni['self_size']] for i in backing),
            'reachable_self_bytes_may_share':sum(n[i*nw+ni['self_size']] for i in seen|backing)},
        'native_classes':[{'name':strings[name],'count':total} for total,name in native_top],
        'dom_tags':dict(dom_tags),'detached_dom_count':len(detached),
        'detached_dom_examples':[{'node':describe(i),'root_path':root_path(i)} for i in detached[:5]],
        'largest_nodes':[{'node':describe(int(i)),'root_path':root_path(int(i))} for i in largest],
        'number_examples':[{'node':describe(i),'root_path':root_path(i)} for i in number_examples],
        'type_counts':{kind:int(np.count_nonzero(nodes[:,ni['type']]==index)) for index,kind in enumerate(types)},
        'type_self_bytes':{kind:int(np.sum(sizes[nodes[:,ni['type']]==index])) for index,kind in enumerate(types)},
        'detachedness_counts':dict(zip(*[a.tolist() for a in np.unique(nodes[:,ni['detachedness']],return_counts=True)])),
        'limitations':'Shortest non-weak root paths, including V8 internal/ephemeron edges, are not dominator retained sizes. Reachable historical path strings and external backing can be shared. Snapshot names may be truncated; name_chars is not the original string length. Snapshots force GC and never replace uncollected limits.'}
    del n,e,s,nodes,edges,raw_nodes,raw_edges
    return result


if __name__=='__main__':
    source, output = map(Path,sys.argv[1:])
    with tempfile.TemporaryDirectory(prefix='cde2-heap-') as scratch:
        result=summarize(source,Path(scratch))
    with output.open('x') as file: json.dump(result,file,indent=2)
    print(json.dumps({'snapshot':str(source),'nodes':result['nodes'],'output':str(output)}),flush=True)
