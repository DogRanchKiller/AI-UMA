import hashlib
import io
import json
from urllib.parse import unquote

import pytest

from deploy import hk_pages


@pytest.fixture
def receipt(tmp_path):
    names = ['index.html', 'data.json', 'pages.json', 'pages-index.json', 'brief-worker.js']
    channels = hk_pages.online.CHANNELS + hk_pages.online.RESEARCH_CHANNELS
    names += [f'page-{channel}.json' for channel in channels]
    names += [f'page-detail-{i}.json' for i in range(32)]
    names += ['page-directory.json', 'page-market-0.json', 'page-market-1.json']
    files = {name: hashlib.sha256(name.encode()).hexdigest() for name in names}
    files['.nojekyll'] = hashlib.sha256(b'').hexdigest()
    proof = dict(day='2026-12-17', commit='a' * 40, pages=dict.fromkeys(channels, 'b' * 64), files=files)
    path = tmp_path / 'online_receipt.json'
    path.write_text(json.dumps(proof), encoding='utf8')
    return path, proof


@pytest.fixture
def network(monkeypatch):
    requests = []
    replies = {}

    class Connection:
        def __init__(self, host, timeout):
            assert host == 'dogranchkiller.github.io' and timeout > 0

        def request(self, method, path, headers):
            assert method == 'GET' and path.startswith('/ashare-live/') and path.isascii()
            self.name = unquote(path.removeprefix('/ashare-live/'))
            requests.append(self.name)

        def getresponse(self):
            reply = replies.get(self.name, (200, self.name.encode()))
            if isinstance(reply, Exception):
                raise reply
            status, body, *remaining = reply
            response = io.BytesIO(body)
            response.status = status
            response.length = remaining[0] if remaining else 0
            return response

        def close(self):
            pass

    monkeypatch.setattr(hk_pages, 'HTTPSConnection', Connection)
    return requests, replies


def test_all_files_and_failed_run_replaces_old_success(tmp_path, receipt, network):
    path, proof = receipt
    requests, replies = network
    args = ['--data', str(tmp_path), '--day', '2026-12-17']
    assert hk_pages.main(args) == 0
    output = tmp_path / 'pages_readback.json'
    success = json.loads(output.read_bytes())
    assert success['ok'] and success['commit'] == proof['commit'] and success['checked_at']
    assert sorted(requests) == sorted(proof['files'].keys() - {'.nojekyll'})
    assert all(row['bytes'] > 0 and row['http'] == 200 and row['ok'] for row in success['files'].values())

    replies.update({'pages.json': (200, b'old release'), 'index.html': (404, b''),
                    'page-market-0.json': TimeoutError(), 'data.json': (302, b''),
                    'brief-worker.js': (206, b'brief-worker.js'),
                    'pages-index.json': (200, b'pages-index.json', 3)})
    assert hk_pages.main(args) == 1
    failure = json.loads(output.read_bytes())
    assert not failure['ok'] and failure['files'].keys() == success['files'].keys()
    results = failure['files']
    assert results['pages.json']['error'] == 'digest_mismatch'
    assert results['index.html']['http'] == 404 and results['index.html']['error'] == 'not_published'
    assert results['page-market-0.json']['error'] == 'timeout' and results['page-market-0.json']['http'] is None
    assert results['data.json']['http'] == 302 and not results['data.json']['ok']
    assert results['brief-worker.js']['http'] == 206 and not results['brief-worker.js']['ok']
    assert results['pages-index.json']['error'] == 'incomplete_body'
    assert len(requests) == 2 * len(results) and json.loads(path.read_bytes()) == proof


@pytest.mark.parametrize('problem', ['url', 'traversal', 'missing', 'digest', 'pending', 'day', 'shard', 'no_receipt'])
def test_invalid_batch_makes_no_request(tmp_path, receipt, network, problem):
    path, proof = receipt
    if problem in ('url', 'traversal'):
        name = 'https://example.invalid/' if problem == 'url' else '../other/index.html'
        proof['files'][name] = 'f' * 64
    elif problem == 'missing':
        del proof['files']['pages-index.json']
    elif problem == 'shard':
        del proof['files']['page-detail-19.json']
    elif problem == 'digest':
        proof['files']['pages.json'] = 'bad'
    elif problem == 'pending':
        (tmp_path / 'online_repack.pending').touch()
    elif problem == 'day':
        proof['day'] = '2026-12-16'
    path.write_text(json.dumps(proof), encoding='utf8')
    if problem == 'no_receipt':
        path.unlink()
    assert hk_pages.main(['--data', str(tmp_path), '--day', '2026-12-17']) == 1
    assert not json.loads((tmp_path / 'pages_readback.json').read_bytes())['ok']
    assert network[0] == []


def test_batch_changed_during_read(tmp_path, receipt, network, monkeypatch):
    path, proof = receipt
    read = hk_pages._read_file

    def replace_batch(item, deadline):
        if item[0] == 'pages.json':
            path.write_text(json.dumps(dict(proof, commit='c' * 40)), encoding='utf8')
        return read(item, deadline)

    monkeypatch.setattr(hk_pages, '_read_file', replace_batch)
    result = hk_pages.verify(tmp_path)
    assert not result['ok'] and '批次变化' in result['error']
    assert all(row['ok'] for row in result['files'].values())


def test_unsplit_standard_channels(tmp_path, receipt, network):
    path, proof = receipt
    names = {f'page-{k}.json' for k in hk_pages.online.CHANNELS}
    proof['pages'] = {k: proof['pages'][k] for k in hk_pages.online.CHANNELS}
    proof['files'] = {k: v for k, v in proof['files'].items() if not k.startswith('page-') or k in names}
    path.write_text(json.dumps(proof), encoding='utf8')
    assert hk_pages.verify(tmp_path)['ok']
    assert set(network[0]) == proof['files'].keys() - {'.nojekyll'}


def test_batch_timeout_and_interruption_cannot_leave_success(tmp_path, receipt, network, monkeypatch):
    monkeypatch.setattr(hk_pages, 'BATCH_SECONDS', 0)
    args = ['--data', str(tmp_path)]
    assert hk_pages.main(args) == 1
    output = tmp_path / 'pages_readback.json'
    rows = json.loads(output.read_bytes())['files']
    assert len(rows) == len(receipt[1]['files']) - 1
    assert all(not row['ok'] and row['error'] == 'batch_timeout' for row in rows.values())
    assert network[0] == []

    def stop(*args):
        raise KeyboardInterrupt

    output.write_text('{"ok":true}', encoding='utf8')
    monkeypatch.setattr(hk_pages, 'verify', stop)
    with pytest.raises(KeyboardInterrupt):
        hk_pages.main(args)
    partial = json.loads(output.read_bytes())
    assert not partial['ok'] and partial['status'] == 'checking'
