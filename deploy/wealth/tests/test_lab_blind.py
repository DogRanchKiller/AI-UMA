from datetime import datetime
import os

import pandas as pd
import pytest

from ashare import automation, cloud, dialogue, evening, local_backup, paper, paths
from ashare.lab import __main__ as lab, blind, review, sample
from helpers import make_bars


DAY = '2026-12-16'


@pytest.fixture
def batch(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'HOME', paths.ROOT)
    days = pd.bdate_range(end=DAY, periods=61).strftime('%Y-%m-%d').tolist()
    days += ['2026-12-17', '2026-12-18', '2026-12-21']
    bars = make_bars('sh600001', [10.]*61+[9.6, 8.64, 9.], days=days)
    bars.loc[bars.date == days[-3], 'open'] = 10.
    bars.loc[bars.date == days[-2], 'open'] = 8.64
    bars.loc[bars.date == days[-1], 'open'] = 9.
    track = pd.DataFrame(columns=['date','code'])
    panel, _ = sample._panel(bars, days, track, tmp_path/'daily')
    ctx = dict(day=DAY, calendar=days, panel=panel, bars=bars, out=tmp_path/'research/model-lab',
               results={'3': {'candidates':[dict(code='sh600001', horizon=1, strategy='测试')]}})
    stage = review.run(ctx)
    root = ctx['out']/'blind'/DAY
    blind.publish(root,stage,'version1',datetime.fromisoformat(DAY+'T16:00+08:00'))
    for name,role in review.ROLES.items():
        row = dict(stage['packets'][role]['answers'][0], reviewer=name, evidence='r1=0', risk='成交受阻',
                   invalidate='次日下跌超3%', check=dict(field='r1',op='<',value=-3),
                   p_net_positive={'Birch':.8,'Cedar':.6,'Maple':None}[name])
        target = root/'answers'/f'{name}.json'
        paper._write(target,[row])
        stamp = datetime.fromisoformat(DAY+'T21:30+08:00').timestamp()
        os.utime(target,(stamp,stamp))
    monkeypatch.setattr(paper,'_now',lambda:datetime.fromisoformat(DAY+'T21:35+08:00'))
    return ctx, root


def result(ctx):
    ctx['reviews'] = blind.load(ctx)
    stage = review.run(ctx)
    blind.reconcile(ctx,stage)
    return stage


def test_cutoff_packet_and_original_answer_are_checked_independently(batch,monkeypatch):
    ctx, root = batch
    assert not result(ctx)['checks']
    assert blind.capture().count('1 题') == 3
    assert automation._blind(DAY,result(ctx)) == '3/3'
    receipt = root/'receipts/Birch.json'
    before = receipt.read_bytes()
    file = root/'answers/Birch.json'
    file.write_bytes(file.read_bytes()+b' ')
    assert 'Birch 待核' in blind.capture()
    assert receipt.read_bytes() == before
    assert result(ctx)['checks'][0]['missing'] == ['Birch']
    assert automation._blind(DAY,result(ctx)) == '2/3'
    (root/'receipts/Maple.json').unlink()
    monkeypatch.setattr(paper,'_now',lambda:datetime.fromisoformat(DAY+'T21:38+08:00'))
    assert '非本机收卷窗口' in blind.capture()
    assert result(ctx)['metrics']['missing_answers'] == 2
    with pytest.raises(ValueError, match='窗口'):
        blind.verified(root,'Maple',blind.packets(root)['challenge'],capture=True)
    file = root/'challenge.json'
    file.write_bytes(file.read_bytes()+b' ')
    assert not result(ctx)['checks'] and '封存不符' in automation._blind(DAY,{})
    blind.publish(root.parent/'2026-12-15',{},'v',paper._now())
    assert not (root.parent/'2026-12-15').exists()


def test_prepared_before_window_cannot_be_registered(batch):
    ctx, root = batch
    stamp = datetime.fromisoformat(DAY+'T20:59+08:00').timestamp()
    os.utime(root/'answers/Birch.json',(stamp,stamp))
    assert 'Birch 待核' in blind.capture()
    assert result(ctx)['checks'][0]['missing'] == ['Birch']


def test_actual_exit_after_limit_and_missing_answer_replay(batch):
    ctx, root = batch
    ctx['day'] = '2026-12-21'
    stage = result(ctx)
    missed, = stage['omissions']
    assert missed['net_pct'] == pytest.approx(-10.3) and not stage['checks']
    assert stage['metrics']['forward']['1']['n'] == 0
    blind.capture()
    ctx['day'] = DAY
    paper._write(ctx['out']/'latest.json',dict(day=DAY,stages={'7':stage}))
    pending = dialogue.blind(DAY)
    assert '3/3，待计入模型' in pending['receipt'] and '无人作答' not in pending['summary']
    assert not pending['rows']
    case, = result(ctx)['checks']
    assert case['net_pct'] is None and not case['after']
    assert all('待核' in a['recheck'] for a in case['answers'])
    ctx['day'] = '2026-12-18'
    case, = result(ctx)['checks']
    assert case['net_pct'] is None and '顺延期' in case['status']
    assert all('触发失效' in a['recheck'] for a in case['answers'])
    ctx['day'] = '2026-12-21'
    stage = result(ctx)
    case, = stage['checks']
    assert case['exit'] == ctx['day'] and case['net_pct'] == pytest.approx(-10.3)
    assert stage['metrics']['forward']['1'] == dict(n=1,brier=pytest.approx(.49),verdict='样本不足')
    paper._write(ctx['out']/'latest.json',dict(day=ctx['day'],stages={'7':stage}))
    row, = dialogue.blind(ctx['day'])['rows']
    assert row['exit'] == ctx['day'] and '顺延退出' in row['status'] and '触发失效' in row['views'][-1]


def test_complete_does_not_mean_effective():
    days = pd.bdate_range(start=DAY,periods=60).strftime('%Y-%m-%d').tolist()
    rows = [dict(horizon=1, date=days[i], exit=days[i+2], missing=[], net_pct=-2,
                 answers=[dict(p_net_positive=.6),dict(p_net_positive=.8),dict(p_net_positive=None)]) for i in range(58)]
    assert blind._scores(rows[:-1])['1']['verdict'] == '样本不足'
    assert blind._scores(rows)['1'] == dict(n=20,brier=pytest.approx(.49),verdict='未优于中性基准')


def test_independent_relay_submission_captures_matching_proof(batch,monkeypatch,tmp_path):
    ctx, root = batch
    monkeypatch.setattr(paths,'HOME',tmp_path)
    (tmp_path/'private_jobs_enabled').touch()
    monkeypatch.setattr(paths,'PUSH_ENABLED',True)
    (tmp_path/'blind_enabled').touch()
    (tmp_path/'relay_enabled').touch()
    target = root/'answers/Maple.json'
    rows = paper._read(target)
    target.unlink()
    monkeypatch.setattr(evening.ai_relay,'settings',lambda *, reviewer:dict(model='fixture'))
    prompts = []
    def reply(instruction, packet, **kwargs):
        assert not target.exists()
        assert kwargs['reviewer'] == 'Maple' and packet == paper._read(root/'challenge.json')
        prompts.append(instruction)
        return rows if '缺可复核的次日失效条件' in instruction else [dict(rows[0],check=None)]
    monkeypatch.setattr(evening.ai_relay,'_ask',reply)
    with pytest.raises(FileNotFoundError, match='Birch.json'):
        evening.run('Maple')
    assert not prompts and not target.exists()
    analyst = blind.packets(root)['analyst']
    originals = []
    for name in ('Birch', 'Cedar'):
        originals.extend(paper._read(root/'answers'/f'{name}.json'))
        blind.verified(root, name, analyst, capture=True)
    assert '已核 1 题' in evening.run('Maple')
    assert '已有有效答卷' in evening.run('Maple')
    assert len(prompts) == 2
    assert blind.load(ctx) == originals + rows


def test_import_cannot_replace_official_results_or_seals(batch, monkeypatch, tmp_path):
    ctx, root = batch
    blind.capture()
    monkeypatch.setattr(paths, 'REPORTS', tmp_path/'reports')
    monkeypatch.setattr(paths, 'PAPER', tmp_path/'paper')
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    monkeypatch.setattr(paths, 'SEED', tmp_path/'seed')
    monkeypatch.setattr(lab.sample, 'load', lambda:dict(ctx, verified=[]))
    original = ctx['out']/'latest.json'
    paper._write(original, {'original': True})
    lab.refresh(review_files=[root/'answers/Birch.json'])
    assert paper._read(original) == {'original': True}
    assert (ctx['out']/'imported.json').is_file() and not (ctx['out']/'versions').exists()
    private = set(cloud._state_files(False))
    assert root/'seal.json' in private and root/'receipts/Birch.json' in private
    assert ctx['out']/'imported.json' not in private
    local_backup.save(DAY)
    target = tmp_path.parent/(tmp_path.name+'-restore')
    local_backup.restore(DAY,target)
    assert blind.load(dict(ctx,out=target/'data/research/model-lab')) == blind.load(ctx)
