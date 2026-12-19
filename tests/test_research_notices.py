import hashlib
import json
from types import SimpleNamespace

import pytest

from ashare import paths, research_evidence, research_notices

DAY = '2026-12-17'
NAMES = {'sz000001': '平安银行', 'sh600000': '浦发银行'}
PDF = b'%PDF-1.7\n%%EOF\n'
DIRECTORY = {'stockList': [dict(code='000001', orgId='a', zwjc='平安银行'),
                           dict(code='600000', orgId='b', zwjc='浦发银行')]}
DOC = dict(secCode='000001', secName='平安银行', orgId='a', announcementId='123',
           announcementTime=1797436800000, adjunctUrl='finalpage/2026-12-17/123.PDF',
           announcementTitle='董事会决议公告')
PAGE = dict(totalAnnouncement=1, announcements=[DOC], hasMore=False)
EMPTY = dict(totalAnnouncement=0, announcements=[], hasMore=False)


@pytest.fixture
def feed(tmp_path, monkeypatch):
    replies = [DIRECTORY]
    calls = []

    def request(self, method, url, data, **kwargs):
        calls.append((url, data))
        reply = replies.pop(0)
        raw = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
        return SimpleNamespace(content=raw, status_code=200, headers={})

    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(research_notices.requests.Session, 'request', request)
    monkeypatch.setattr(research_notices.time, 'sleep', lambda seconds: None)
    return tmp_path / 'research-evidence' / DAY / 'notice', replies, calls


def test_missing_pdf_keeps_catalog_then_resumes_and_reads(feed):
    folder, replies, calls = feed
    replies.extend([PAGE, PAGE, b'%PDF-1.7\n'])
    summary = research_notices.collect(DAY, NAMES)
    assert summary['missingPdfs'] == 1 and summary['zeroRechecked'] == 1
    assert calls[1][1]['seDate'] == '2026-12-11~2026-12-17'
    assert calls[2][1]['stock'] == '600000,b;000001,a'
    assert calls[1][1]['column'] != calls[2][1]['column']
    doc = json.loads((folder / 'index.json').read_bytes())['announcements']['123']
    assert doc['pdf'] is None and doc['title'] == '董事会决议公告'
    preview = {code:{} for code in NAMES}
    research_evidence.notices(DAY, NAMES, preview)
    assert preview['sz000001']['notices'][0]['level'] == 'title'
    assert json.loads((folder / 'raw' / doc['raw']).read_bytes())['announcements'][doc['index']] == DOC
    replies.append(PDF)
    assert research_notices.collect(DAY, NAMES)['pdfs'] == 1
    assert research_notices.collect(DAY, NAMES)['missingPdfs'] == 0
    assert len(calls) == 5 and calls[-1] == (doc['url'], None)
    rows = {code: {} for code in NAMES}
    research_evidence.notices(DAY, NAMES, rows)
    assert rows['sz000001']['notices'][0]['title'] == '董事会决议公告'
    assert rows['sh600000']['notices'] == []
    (folder / 'raw/123.PDF').write_bytes(b'changed')
    with pytest.raises(ValueError, match='回执不符'):
        research_notices.collect(DAY, NAMES)


def test_verified_body_reverts_to_pending_if_changed_or_unbound(feed):
    folder, replies, _ = feed
    replies.extend([PAGE, PDF])
    names = {'sz000001':'平安银行'}
    research_notices.collect(DAY, names)
    fact = dict(code='sz000001', sha256=hashlib.sha256(PDF).hexdigest(), pages=[1],
                level='checked', fact='核对董事会决议')
    raw = json.dumps(dict(day=DAY, announcements={'123':fact})).encode()
    extra = folder/'extra.json'
    extra.write_bytes(raw)

    def item():
        rows = {'sz000001':{}}
        research_evidence.notices(DAY, names, rows)
        return rows['sz000001']['notices'][0]

    assert item()['level'] == 'pending'
    (folder/'extra.sha256').write_text(hashlib.sha256(raw).hexdigest(), encoding='ascii')
    assert item()['level'] == 'checked' and '第 1 页' in item()['note']
    extra.write_bytes(raw + b' ')
    assert item()['level'] == 'pending' and item()['title'] == DOC['announcementTitle']


def test_reuses_prior_pdf_and_requires_positive_control(feed):
    folder, replies, calls = feed
    prior = folder.parent.parent / '2026-12-18/notice'
    (prior / 'raw').mkdir(parents=True)
    (prior / 'raw/123.PDF').write_bytes(PDF)
    doc = dict(code='sz000001', orgId='a', day=DAY, url='https://static.cninfo.com.cn/' + DOC['adjunctUrl'],
               pdf={'sha256': hashlib.sha256(PDF).hexdigest()})
    (prior / 'index.json').write_text(json.dumps(dict(source='CNINFO', announcements={'123': doc})))
    replies.extend([PAGE, EMPTY])
    summary = research_notices.collect(DAY, NAMES)
    assert summary['missing'] == 1 and summary['zeroRechecked'] == 0
    assert len(calls) == 3 and (folder / 'raw/123.PDF').read_bytes() == PDF
    assert json.loads((folder / 'raw/receipts.jsonl').read_bytes().splitlines()[-1])['reusedFrom'].endswith('123.PDF')
    with pytest.raises(ValueError, match='保留原档'):
        research_notices.collect('2026-12-18', NAMES)


def test_only_zero_records_still_rechecked(feed):
    folder, replies, calls = feed
    replies.extend([EMPTY, EMPTY])
    assert research_notices.collect(DAY, NAMES)['zeroRechecked'] == 2
    assert len(calls) == 3
    proof = json.loads((folder / 'index.json').read_bytes())['stocks']['sz000001']['zeroRecheck']
    (folder/'raw'/proof).write_bytes(b'{}')
    rows = {code:{} for code in NAMES}
    research_evidence.notices(DAY, NAMES, rows)
    assert all('notices' not in row for row in rows.values())


def test_append_keeps_old_batches_and_reordered_subset_is_offline(feed):
    folder, replies, calls = feed
    replies.extend([PAGE, PDF])
    research_notices.collect(DAY, {'sz000001': '平安银行'})
    index = folder / 'index.json'
    original = json.loads(index.read_bytes())
    replies.extend([EMPTY, PAGE])
    summary = research_notices.collect(DAY, dict(reversed(NAMES.items())))
    assert calls[3][1]['stock'] == '600000,b'
    assert calls[4][1]['stock'] == '600000,b;000001,a'
    merged = json.loads(index.read_bytes())
    for section in ('stocks', 'announcements', 'batches', 'rawHashes'):
        for key, value in original[section].items():
            assert merged[section][key] == value
    assert merged['stocks']['sh600000']['batch'] == 'b02'
    assert summary['stocks'] == 2 and summary['zeroRechecked'] == 1
    before = index.read_bytes()
    for names in (NAMES, dict(reversed(NAMES.items())), {'sh600000': '浦发银行'}):
        assert research_notices.collect(DAY, names) == summary
        assert index.read_bytes() == before
    assert len(calls) == 5


def test_append_only_new_codes_and_continue_zero_checks(feed):
    folder, replies, calls = feed
    replies.extend([EMPTY, EMPTY, EMPTY, EMPTY])
    for code, name in NAMES.items():
        research_notices.collect(DAY, {code: name})
    merged = json.loads((folder / 'index.json').read_bytes())
    assert list(merged['batches']) == ['b01', 'check_zero_01', 'b02', 'check_zero_02']
    assert merged['summary']['zeroRechecked'] == 2
    assert len(calls) == 5


@pytest.mark.parametrize('pages', [
    [dict(PAGE, totalAnnouncement=2)],
    [dict(PAGE, totalAnnouncement=2, hasMore=True), dict(PAGE, totalAnnouncement=2)],
    [dict(PAGE, announcements=[dict(DOC, orgId='b')])],
    [dict(PAGE, announcements=[dict(DOC, adjunctUrl='finalpage/2026-12-18/123.PDF')])],
])
def test_rejects_incomplete_duplicate_or_unrelated_records(feed, pages):
    folder, replies, _ = feed
    replies.extend(pages)
    with pytest.raises(ValueError):
        research_notices.collect(DAY, NAMES)
    assert not (folder / 'index.json').exists()
