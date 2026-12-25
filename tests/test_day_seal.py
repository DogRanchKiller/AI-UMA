from datetime import datetime
import json

from ashare import day_seal, paths


def test_seal_keeps_old_version_deduplicates_and_detects_changed_object(tmp_path, monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path)
    day = '2026-12-25'
    folder = tmp_path/'daily'/day
    folder.mkdir(parents=True)
    for name in ('market.csv','summary.json','picks.csv','source.txt','zt.csv','zb.csv','dt.csv','yzt.csv'):
        (folder/name).write_bytes(b'original')
    (tmp_path/'recs').mkdir()
    rec = tmp_path/'recs'/f'{day}.json'
    rec.write_bytes(b'first')
    now = datetime.fromisoformat(day+'T18:00+08:00')
    first = day_seal.save(now, closing=True)
    raw = first.read_bytes()
    rec.write_bytes(b'later')
    second = day_seal.save(now.replace(hour=21,minute=40))
    assert day_seal.save(now.replace(hour=22,minute=5)) == second
    assert {p.name for p in first.parent.iterdir()} == {'1800.json','2140.json'}
    assert first.read_bytes() == raw and day_seal.check(day)[0]
    objects = tmp_path/'mainline/objects'
    assert len(list(objects.iterdir())) == 3
    old = objects/json.loads(raw)['files']['recs/2026-12-25.json']['sha256']
    assert old.read_bytes() == b'first'
    old.write_bytes(b'other')
    assert day_seal.check(day) == (False,'1800.json recs/2026-12-25.json 摘要不符')
