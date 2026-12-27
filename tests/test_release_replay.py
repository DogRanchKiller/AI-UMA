import json
import os
from datetime import date, datetime

import pytest

from ashare import automation, paths
from scripts import release


@pytest.mark.parametrize('stamp,expected', [('2026-12-11',True),('2026-12-10',False),('2026-12-17',False)])
def test_weekly_archive_requires_then_current_reports(tmp_path,monkeypatch,stamp,expected):
    monkeypatch.setattr(paths,'DATA',tmp_path)
    monkeypatch.setattr(paths,'REPORTS',tmp_path)
    for name in ('体检','规则'):
        (tmp_path/f'{name}.html').write_text(f'到 {stamp} 的日线',encoding='utf8')
    (tmp_path/'research').mkdir()
    release.write(tmp_path/'research/method-study.json',dict(end=stamp))
    (tmp_path/'position_study').mkdir()
    report = tmp_path/'position_study/报告.md'
    report.write_text('周检',encoding='utf8')
    when = datetime.fromisoformat(stamp+'T12:00').timestamp()
    os.utime(report,(when,when))
    results = {}
    def check(name,ok,detail):
        results[name] = ok
    automation._weekly_checks('2026-12-16',check,as_of=date(2026,12,16))
    assert results=={k:expected for k in ('体检周检','规则周检','方法验证周检','仓位退出周检')}
    if expected:
        automation._weekly_checks('2026-12-16',check,as_of=date(2026,12,27))
        assert not any(results.values())


@pytest.mark.parametrize('changed',[None,'check.json','detail.csv','radar.json'])
def test_release_compares_minute_outputs_before_explanations(tmp_path,monkeypatch,changed):
    day = '2026-12-16'
    candidate = tmp_path/'candidate'
    base = tmp_path/'base'
    def minute_files(state):
        folder = state/'data/minute'/day
        folder.mkdir(parents=True)
        for name in ('check.json','detail.csv','radar.json'):
            (folder/name).write_bytes(b'original')
        return folder
    (base/'state').mkdir(parents=True)
    monkeypatch.setattr(release,'child',lambda app,state,*args:minute_files(state))
    folder = minute_files(candidate)
    if changed:
        (folder/changed).write_bytes(b'changed')
    original = {'分钟采样与核对':dict(ok=False,detail='2/3 个报价点'),
                '名单外轮巡':dict(ok=False,detail='完整 0 轮')}
    checks = {'分钟采样与核对':dict(ok=False,detail='2/3 个报价点，不可比较 09:30 未来报价'),
              '名单外轮巡':dict(ok=False,detail='完整 0 轮，缺点轮次不作连续比较。缺 1 点')}
    log = tmp_path/'audit.log'
    if changed:
        with pytest.raises(ValueError,match=changed):
            release._minute_evidence(base,candidate,day,checks,log)
        return
    release._minute_evidence(base,candidate,day,checks,log)
    raw = json.loads(log.with_suffix('.minutes.json').read_bytes())['raw']
    assert '未来报价' in raw['分钟采样与核对']['detail']
    assert checks == original and release.compare(original,checks)==[]
    checks['分钟采样与核对']['detail'] = '1/3 个报价点'
    checks['名单外轮巡']['ok'] = True
    assert set(release.compare(original,checks))==set(original)


def test_release_rejects_missing_check_and_failed_model():
    base = {'模型研究':dict(ok=True),'方法验证周检':dict(ok=True)}
    assert set(release.compare(base,{'模型研究':dict(ok=False)}))==set(base)
