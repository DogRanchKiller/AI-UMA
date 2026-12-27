import hashlib
import json
import os
import sys

import pytest

from ashare import backup, local_backup as local, paths


DAY = '2026-12-14'
SLOT = f'minute/{DAY}/slots/0930.json'
OBSERVATIONS = (f'automation/{DAY}-noon.txt', f'automation/{DAY}-close.txt',
                f'selection-study/{DAY}/ai/packet.json', f'selection-study/{DAY}/joint/receipt.json',
                f'minute/{DAY}/followup/0945.json', f'minute/{DAY}/quote-followup.json',
                'dialogue/close.json', f'dialogue/events/{DAY}.json', 'minute/radar-events.csv', f'minute/{DAY}/radar-base.json',
                f'minute/{DAY}/radar-noon.json', f'minute/{DAY}/radar/0930.json', f'minute/{DAY}/radar.json')
PROOF = f'daily/{DAY}/midday.sha256'


@pytest.fixture
def archive(tmp_path, monkeypatch):
    root = tmp_path / 'work' / 'data'
    monkeypatch.setattr(paths, 'DATA', root)
    monkeypatch.setattr(paths, 'DAILY', root / 'daily')
    monkeypatch.setattr(paths, 'PAPER', root / 'paper')

    def put(path, raw):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()

    for account in ('paper', 'paper-a2'):
        folder = root / account / 'inputs' / DAY
        files = {name: put(folder / name, raw) for name, raw in [
            ('state.json', b'{}'), ('picks.csv', b'code,name\nsh600000,A'),
            ('holdings.csv', b'code\n'), ('复盘.md', b'report')]}
        if account == 'paper-a2':
            files['k_sh600000.md'] = put(folder / 'k_sh600000.md', b'K-line')
        digest = put(folder / 'manifest.json', json.dumps(dict(files=files)).encode())
        if account == 'paper':
            record = dict(order=dict(signal_day=DAY), inputs_sha256=digest)
            put(root / account / 'orders' / f'{DAY}.json', json.dumps(record).encode())
    sha = put(root / f'daily/{DAY}/midday.csv', b'code,amount\nsh600000,123')
    put(root / PROOF, f'{DAY} {sha}'.encode())
    for name in (SLOT, *OBSERVATIONS, f'decision/D1/plans/{DAY}.json', f'decision/D1/book/{DAY}.json',
                 'research/model-lab/versions/registry.json', 'factors/v1/registration.json',
                 'position_study/registration.json', 'site_key.json', 'backup_enabled', 'paper/drafts/test.json'):
        put(root / name, b'{}')
    local.save(DAY)
    return root, tmp_path / 'recovered'


def test_million_restores_locally_and_missing_receipt_keeps_last_copy(archive, monkeypatch):
    from ashare import cloud

    source, target = archive
    monkeypatch.setattr(paths, 'SEED', source/'raw')
    monkeypatch.setattr(paths, 'REPORTS', source.parent/'复盘')
    (source/f'decision/D1/book/{DAY}.json').write_bytes(b'{"cohorts": [], "results": []}')
    folder = source/'ai_million'
    names = ('opened.json', 'account.json', 'plans/a.json', 'delivery/a.json', 'receipts/a.json',
             'settlement/2026-12-14-sh600000.json', 'research/2026-12-14.json', 'monitor/2026-12-14.json')
    for name in (*names, 'drafts/ignored.json'):
        (folder/name).parent.mkdir(exist_ok=True, parents=True)
        (folder/name).write_bytes(json.dumps(name).encode())
    local.save(DAY)
    assert not any(p.is_relative_to(folder) for p in cloud._state_files(False))
    (folder/'receipts/a.json').rename(folder/'withheld')
    with pytest.raises(ValueError, match='ai_million/receipts/a.json'):
        local.save(DAY)
    local.restore(DAY, target)
    restored = target/'data/ai_million'
    assert {p.relative_to(restored).as_posix(): json.loads(p.read_bytes()) for p in restored.rglob('*.json')} == {
        name: name for name in names}


def test_restore_scope_and_separate_private_list(archive):
    source, target = archive
    assert 'A2 原包 1 份' in local.check(DAY)
    local.restore(DAY, target)
    for name in (SLOT, PROOF, *OBSERVATIONS, f'paper-a2/inputs/{DAY}/k_sh600000.md', f'decision/D1/plans/{DAY}.json',
                 f'decision/D1/book/{DAY}.json', 'research/model-lab/versions/registry.json',
                 'factors/v1/registration.json', 'position_study/registration.json'):
        assert (target / 'data' / name).read_bytes() == (source / name).read_bytes()
    for name in ('site_key.json', 'backup_enabled', 'paper/drafts/test.json'):
        assert not (target / 'data' / name).exists()
    assert 'midday.sha256' not in backup.DAILY
    assert not any('inputs' in p.parts and p.name != 'manifest.json' for p in backup._paper_files())
    with pytest.raises(ValueError, match='全新目录'):
        local.restore(DAY, target)


@pytest.mark.parametrize('missing', [PROOF, SLOT, 'position_study/registration.json',
                                    f'decision/D1/book/{DAY}.json', f'paper-a2/inputs/{DAY}'])
def test_verify_detects_whole_unordered_pack_and_missing_files(archive, monkeypatch, capsys, missing):
    _, target = archive
    local.restore(DAY, target)
    path = target / 'data' / missing
    path.rename(path.with_suffix('.lost'))
    monkeypatch.setattr(sys, 'argv', ['local_backup', 'verify', DAY, str(target)])
    with pytest.raises(SystemExit) as failed:
        local.main()
    assert failed.value.code == 1 and missing in capsys.readouterr().err


def test_research_sources_restore_and_missing_evidence_blocks_replacement(archive):
    source, target = archive
    names = [f'scout/{DAY}/v1/scan.json', f'scout/{DAY}/v1/event-abc.json',
             f'scout-reviews/{DAY}/sh600000-20261219-024819-643139.json',
             f'scout-eligibility/plans/{DAY}/v1/a.json', 'scout-eligibility/strategies/sample/a.json',
             f'supplement-close/{DAY}-sources/flow/raw/sina_1.json',
             f'research-evidence/{DAY}/exchange/sz-margin.xlsx.meta', f'research-evidence/{DAY}/notice/raw/1.PDF']
    for name in names:
        path = source/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(name.encode())
    local.save(DAY)
    path.rename(path.with_suffix('.lost'))
    with pytest.raises(ValueError,match='原档比上次少了'):
        local.save(DAY)
    local.restore(DAY,target)
    for name in names:
        assert (target/'data'/name).read_bytes() == name.encode()


def test_income_restore_requires_both_summaries_and_preserves_previous_copy(archive):
    source, target = archive
    folder = source/'research'/'factor-study'/'income'
    folder.mkdir(parents=True)
    (folder/'returns.csv').write_bytes(b'full')
    with pytest.raises(ValueError,match='长期研究汇总'):
        local.save(DAY)
    (folder/'rolling.csv').write_bytes(b'windows')
    (folder/'trades.csv').write_bytes(b'trades')
    local.save(DAY)
    folder.rename(folder.with_name('lost'))
    with pytest.raises(ValueError,match='原档比上次少了'):
        local.save(DAY)
    local.restore(DAY,target)
    recovered = target/'data'/'research'/'factor-study'/'income'
    assert (recovered/'returns.csv').read_bytes() == b'full'
    assert (recovered/'rolling.csv').read_bytes() == b'windows'
    assert not (recovered/'trades.csv').exists()


def test_same_length_and_mtime_cannot_pass_verification(archive):
    source, target = archive
    local.restore(DAY, target)
    files = local._load(DAY)
    for path in (target / 'data' / SLOT, local.store() / '内容' / files[SLOT]):
        stamp = path.stat().st_mtime_ns
        path.write_bytes(b'[]')
        os.utime(path, ns=(stamp, stamp))
        with pytest.raises(ValueError, match='副本内容不符'):
            if path.is_relative_to(target):
                local._verify(target / 'data', files)
            else:
                local.restore(DAY, target.parent / 'bad')
    assert not (target.parent / 'bad').exists() and (source / SLOT).read_bytes() == b'{}'


def test_missing_bound_pack_does_not_replace_good_copy(archive):
    source, target = archive
    original = source / 'paper' / 'inputs' / DAY
    original.rename(original.with_suffix('.lost'))
    with pytest.raises(ValueError, match='A1 .*资料包'):
        local.save(DAY)
    local.restore(DAY, target)
    assert (target / 'data' / 'paper' / 'inputs' / DAY / '复盘.md').read_bytes() == b'report'


def test_corrupt_originals_cannot_be_resealed(archive):
    source, _ = archive
    card = source / 'paper-a2' / 'inputs' / DAY / 'k_sh600000.md'
    card.write_bytes(b'K-xxxx')
    with pytest.raises(ValueError, match='A2 .*资料包'):
        local.save(DAY)
    card.write_bytes(b'K-line')
    (source / PROOF).with_suffix('.csv').write_bytes(b'code,amount\nsh600000,124')
    with pytest.raises(ValueError, match='午间校验'):
        local.save(DAY)
