import copy
import json
import sys
import threading
import time
from pathlib import Path
from urllib.request import urlopen

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from node import Node, NodeClient, NodeError, make_http_server, block_from_dict


@pytest.fixture
def network(tmp_path):
    running = []
    def start(name, peers=None, leader=False):
        node = Node(name, tmp_path / name / 'chain.json', is_leader=leader, peers=peers or [])
        server = make_http_server(node, port=0)
        node.my_url = f'http://127.0.0.1:{server.server_address[1]}'
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        running.append((node, server, thread))
        return node
    def stop(node):
        item = next(x for x in running if x[0] is node)
        _, server, thread = item
        node.stop()
        server.shutdown()
        server.server_close()
        thread.join(3)
        running.remove(item)
    yield start, stop
    for node, _, _ in running[:]:
        stop(node)


def wait_for(predicate, timeout=18):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.1)
    assert predicate(), 'Синхронизация не завершилась вовремя'


def three(network):
    start, _ = network
    a, b, c = [start(name, leader=(name == 'a')) for name in ('a', 'b', 'c')]
    for node in (a, b, c):
        node.peers[:] = [p.my_url for p in (a, b, c) if p is not node]
        node.consensus.total_nodes = 3
    return a, b, c


def same(a, b):
    x, y = a.status(), b.status()
    return x['height'] == y['height'] and x['last_hash'] == y['last_hash'] and x['valid'] and y['valid']


def test_01_three_nodes(network):
    a, b, c = three(network)
    assert len({n.node_id for n in (a,b,c)}) == 3
    assert len({n.storage_path for n in (a,b,c)}) == 3
    assert same(a,b) and same(a,c)


def test_02_known_peers(network):
    a,b,c = three(network)
    assert set(a.peers) == {b.my_url,c.my_url}
    assert set(b.peers) == {a.my_url,c.my_url}
    assert set(c.peers) == {a.my_url,b.my_url}


def test_03_auto_sync_three(network):
    a,b,c = three(network)
    a.create({})
    wait_for(lambda: same(a,b) and same(a,c))


def test_04_multiple_missing_blocks(network):
    start,_ = network
    a = start('a')
    for _ in range(3): a.create({})
    b = start('b', [a.my_url])
    wait_for(lambda: same(a,b))
    assert b.status()['height'] == 3
    assert all(a.get_block(i) == b.get_block(i) for i in range(4))


def test_05_detect_lag(network):
    start,_ = network
    a,b = start('a'),start('b')
    a.create({})
    remote = NodeClient(a.my_url)._request('GET','/v1/node')
    assert remote['height'] > b.status()['height']
    assert b.sync_with_peer(a.my_url)['status'] == 'SYNCED'
    assert same(a,b)


def test_06_already_synced(network):
    start,_ = network
    a,b = start('a'),start('b')
    assert b.sync_with_peer(a.my_url)['status'] == 'ALREADY_SYNCED'
    assert b.status()['height'] == 0


def test_07_restart_catchup(network):
    start,stop = network
    a = start('a')
    b = start('b',[a.my_url])
    a.create({})
    wait_for(lambda: same(a,b))
    stop(b)
    for _ in range(3): a.create({})
    b = start('b',[a.my_url])
    assert b.status()['height'] == 1
    wait_for(lambda: same(a,b))
    assert b.status()['height'] == 4


def test_08_unavailable_peer(network):
    start,stop = network
    a,b = start('a'),start('b')
    url = a.my_url
    stop(a)
    before = b.storage_path.read_bytes()
    with pytest.raises(NodeError, match='SYNC_FAILED'):
        b.sync_with_peer(url)
    assert b.storage_path.read_bytes() == before
    assert b.status()['valid']


@pytest.mark.parametrize('damage', ['hash','record','previous','schema'])
def test_09_invalid_remote_block(network, monkeypatch, damage):
    start,_ = network
    a,b = start('a'),start('b')
    a.create({})
    block = a.get_block(1)
    if damage == 'hash': block['hash'] = 'f'*64
    elif damage == 'record': block['records'][0]['event_type'] = 'CANCELLED'
    elif damage == 'schema': block['schema_version'] = 999
    else:
        obj = block_from_dict(block)
        obj.previous_hash = 'f'*64
        block['previous_hash'] = obj.previous_hash
        block['hash'] = obj.calculate_hash()
    original = a.get_block
    monkeypatch.setattr(a,'get_block',lambda i: copy.deepcopy(block) if i == 1 else original(i))
    before = b.storage_path.read_bytes()
    with pytest.raises(ValueError): b.sync_with_peer(a.my_url)
    assert b.storage_path.read_bytes() == before
    assert b.status()['height'] == 0 and b.status()['valid']


def test_10_duplicate_record_rejected(network):
    start,_ = network
    a,b = start('a'),start('b')
    first = a.create({})
    b.accept(first)
    obj = block_from_dict(first)
    obj.index = 2
    obj.previous_hash = first['hash']
    from node import block_to_dict
    obj.hash = obj.calculate_hash()
    before = b.storage_path.read_bytes()
    with pytest.raises(ValueError): b.accept(block_to_dict(obj))
    assert b.storage_path.read_bytes() == before
    assert b.status()['valid']


def test_11_consensus_three(network):
    a,b,c = three(network)
    result = NodeClient(a.my_url)._request('POST','/v1/records',{})
    assert result['status'] == 'COMMITTED'
    wait_for(lambda: same(a,b) and same(a,c))
    assert a.status()['height'] == 1


def test_12_quorum_without_one_node(network):
    a,b,c = three(network)
    network[1](c)
    assert a.create_record({})['status'] == 'COMMITTED'
    wait_for(lambda: same(a,b))


def test_13_no_quorum(network):
    a,b,c = three(network)
    network[1](b); network[1](c)
    with pytest.raises(NodeError, match='QUORUM_NOT_REACHED'): a.create_record({})
    assert a.status()['height'] == 0


def test_14_duplicate_commit(network):
    start,_ = network
    a,b = start('a'),start('b')
    block = a.create({})
    b.receive_commit(block)
    before = b.storage_path.read_bytes()
    try: b.receive_commit(block)
    except ValueError: pass
    assert b.storage_path.read_bytes() == before
    assert b.status()['valid']


def test_15_ui_available(network):
    start,_ = network
    a = start('a')
    with urlopen(a.my_url, timeout=3) as response:
        assert response.status == 200
        assert '/v1/records' in response.read().decode('utf-8')
