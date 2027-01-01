"""统一版准入用隔离进化账，所有行情和审核答卷均为合成数据。"""
from datetime import date, datetime, timedelta
import json

import pytest

from ashare import (evo_governance, evo_research, evo_store, evolution, exchange_calendar, paths,
                    research_levels, scout_archive, scout_eligibility as gate)


AT = datetime.fromisoformat('2026-12-25T15:05:00+08:00')
UNTIL = datetime.fromisoformat('2026-12-28T15:00:00+08:00')


def seal(cert, at=AT):
    raw = scout_archive._encode(dict(schema=1, at=at.isoformat(), payload=cert))
    file = gate._strategy_dir(cert['id'])/(scout_archive._digest(raw)+'.json')
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(raw)
    return file


def evidence(case='valid'):
    days = list(exchange_calendar.confirmed_sessions(date(2025,1,2),date(2026,11,30)))
    book = evo_store.Book()
    spec = dict(id='S401', name='隔离突破', reason='按金额检验',
                rule=dict(pool='breakout', ranges={'amount':[1e8,1e13]}, rank='amount', top=1, hold=1))
    def evening(day):
        return datetime.combine(day, AT.time(), AT.tzinfo)
    def batch(i):
        return dict(n=1, start=str(days[3*i]), end=str(days[3*i+2]), net=1., base=.3, market=.2,
                    stress=.6, drawdown=0., nav=[1.,1.01], filled=1, market_missing=0)
    start = evening(days[179])
    key = evolution._register(book, spec, dict(close=str(days[179]),tags=['趋势']), 'test', start, [])
    v = book.versions[key]
    v['training'] = [dict(batch(i),part='history',codes=['sh600000']) for i in range(60)]
    if case=='holdout':
        v['training'][0]['part'] = 'holdout'
    if case=='drawdown':
        v['training'][0]['nav'][0] = .89
    v['samples'] = list(v['training'])
    if case=='initial_changed':
        v['training'][0] = dict(v['training'][0],net=-16.,nav=[1.,.84],stress=-16.4,drawdown=16.)
        v['samples'] = list(v['training'])
    book.save(start, '收盘', ['登记'])
    if case=='initial_changed':
        v['training'][0] = dict(batch(0),part='history',codes=['sh600000'])
    for i in range(60,100):
        stage = 'independent' if i<80 else 'forward'
        now = evening(days[3*i])
        signal = dict(day=str(now.date()), at=now.isoformat(), stage=stage, codes=['sh600000'])
        if case=='late' and i==80:
            signal['published_at'] = (now+timedelta(seconds=1)).isoformat()
        v['pending'] = signal
        if case=='same_page' and i==61:
            book.save(now,'收盘',[f"S401 结算 {days[180]} 的独立验证样本",'锁定'])
        elif case!='backfill' or i!=80:
            if case=='same_page' and i==60:
                signal['label'] = '独立验证'
            book.save(now,'收盘',['锁定'])
        row = dict(batch(i), signal=signal)
        if case=='cost' and i==80:
            row['stress'] = .99
        if case=='trim' and i==80:
            row.update(net=20.,stress=19.6,nav=[1.,1.2])
        if case=='trim' and 80<i<99:
            row.update(net=-.1,stress=-.5,nav=[1.,.999])
        if case=='latest' and i==99:
            row.update(net=.4,stress=0.,nav=[1.,1.004])
        v[stage].append(row)
        v['pending'] = None
        if i==60 and case in ('no_settlement','same_page'):
            continue
        if i==60 and case=='changed':
            v[stage][-1] = dict(row,net=-15.,nav=[1.,.85],stress=-15.4,drawdown=15.)
        settled = evening(days[3*i+2])
        book.save(settled.replace(hour=14) if i==60 and case=='early' else settled,'收盘',['结算'])
        v[stage][-1] = row
    when = evening(days[300])
    day = str(when.date())
    book.reports[day] = dict(day=day, close=day, tags=['趋势'], scores={}, summary=[], tasks=[], blocked=True)
    for stage, label in [('training','training_summary'),('independent','independent_summary'),('forward','summary')]:
        v[label] = evo_governance._summary(v[stage])
    request = evo_research.packet(book, key)
    result = dict(passed=True,reason='隔离复核')
    v['review'] = dict(result, version=key, reviewer='独立模型', at=day, trusted=True,
                       samples=request['review']['samples'],evidence=request['fingerprint'])
    book.save(when,'独立复核', ['核验'],version=key,model='独立模型',via='已配置中转',request=request,result=result)
    if case in ('drawdown','trim','latest','no_control'):
        v.update(level=6, active=True, limited=True)
        book.save(when+timedelta(seconds=1),'收盘',['模拟错误的旧等级'])
    else:
        for n, op in enumerate(('limit','activate'),1):
            evo_research.control(book, when+timedelta(seconds=n), op, key, '隔离验证')
    cert = dict(id='s401', name=spec['name'], revision=key, group='突破', owner='test', status='active',
                criteria=evo_store.digest(v['criteria']), reason='隔离验证', expires='2026-12-31T15:00:00+08:00',
                stress=dict(passed=True, report=evo_governance.evidence(v)),
                review=dict(passed=True, report=evo_store.digest(v['review']), reviewer='独立模型'))
    for field, rows in [('history',v['training']),('holdout',v['independent']),('forward',v['forward'])]:
        cert[field] = dict(start=rows[0]['start'],end=rows[-1]['end'],n=len(rows),passed=True,report=evo_store.digest(rows))
    return cert


@pytest.fixture
def unified(tmp_path, monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path/'data')
    monkeypatch.setattr(paths,'DAILY',paths.DATA/'daily')
    (tmp_path/'unified_enabled').touch()


def test_certificate_is_bound_to_originals_and_version(unified):
    cert = evidence()
    gate._validate_strategy(cert,AT)
    for field in ('history','holdout','forward','stress','review'):
        with pytest.raises(ValueError):
            gate._validate_strategy(cert | {field:dict(cert[field],report='文字通过')},AT)
    for field, n in [('history',59),('holdout',19),('forward',19)]:
        with pytest.raises(ValueError,match='样本数'):
            gate._validate_strategy(cert | {field:dict(cert[field],n=n)},AT)
    with pytest.raises(ValueError,match='不独立'):
        gate._validate_strategy(cert | {'review':dict(cert['review'],reviewer=' ＴＥＳＴ ')},AT)
    for change in [dict(group='首板'),dict(criteria='文字标准'),dict(revision='旧版本'),dict(id='s402')]:
        with pytest.raises(ValueError):
            gate._validate_strategy(cert | change,AT)
    seal(cert)
    scan = dict(at=AT.isoformat())
    assert '突破' in research_levels._strategies(scan,UNTIL)
    file = next((paths.DATA/'evolution/registrations').glob('*.json'))
    file.write_text(json.dumps(dict(json.loads(file.read_bytes()),owner='换人')))
    assert not research_levels._strategies(scan,UNTIL)


def test_settlement_and_next_lock_can_share_an_engine_page(unified):
    gate._validate_strategy(evidence('same_page'),AT)


@pytest.mark.parametrize('case', ['holdout','backfill','late','cost','drawdown','trim','latest','no_control',
                                  'initial_changed','changed','no_settlement','early'])
def test_complete_counts_cannot_replace_proof(unified,case):
    cert = evidence(case)
    seal(cert)
    assert not research_levels._strategies(dict(at=AT.isoformat()),UNTIL)
