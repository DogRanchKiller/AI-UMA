import gzip
import json
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from ashare import bars, evidence, paths, recommend, sources, stock_file, trend, web_recommend
from test_board import store  # noqa: F401


CODE = 'sh600009'
DAY = '2026-12-09'


@pytest.mark.parametrize('day, target', [
    ('2025-09-30', '2025-10-09'), ('2025-12-31', '2026-01-05'), ('2026-02-13', '2026-02-24'),
    ('2026-04-03', '2026-04-07'), ('2026-04-30', '2026-05-06'), ('2026-06-18', '2026-06-22'),
    ('2026-09-24', '2026-09-28'), ('2026-09-30', '2026-10-08'), ('2026-12-11', '2026-12-14'),
])
def test_published_exchange_dates(day, target):
    assert recommend.next_weekday(date.fromisoformat(day)) == date.fromisoformat(target)


def test_calendar_and_forward_cutoffs(store):
    def build(day, stamp):
        return recommend.build(day, {}, {}, {}, generated=datetime.fromisoformat(stamp))
    assert not build('2026-09-30', '2026-09-30 14:59')['forward']
    assert build('2026-09-30', '2026-09-30 15:00')['forward']
    assert build('2026-09-30', '2026-10-08 09:14')['forward']
    assert not build('2026-09-30', '2026-10-08 09:15')['forward']
    assert not build('2026-10-01', '2026-10-01 17:00')['forward']
    rec = build('2026-12-31', '2026-12-31 17:00')
    assert rec['target'] == '2027-01-04' and rec['forward']
    rec = build('2027-12-31', '2027-12-31 17:00')
    assert not rec['target'] and not rec['forward']
    assert '交易所日历未覆盖' in web_recommend.page(rec)
    old = dict(build('2026-09-30', '2026-09-30 15:10'), target='2026-10-01')
    assert '原记录日期与交易所日历不符' in web_recommend.page(old) and old['target'] == '2026-10-01'


def _snapshot(day, net, morning, source='新浪', prior=None):
    folder = paths.day_dir(day)
    folder.mkdir(parents=True, exist_ok=True)
    label = sources.SINA_SOURCE if source == '新浪' else '东财'
    summary = dict(day=day, flow_source=source, previous_day=prior)
    (folder / 'summary.json').write_text(json.dumps(summary), encoding='utf8')
    (folder / 'source.txt').write_text(label, encoding='utf8')
    (folder / 'market.csv').write_text(f'code,trade_date,net_main,amount\n{CODE},{day},{net},1000\n', encoding='utf8')
    if morning is not None:
        (folder / 'midday_source.txt').write_text(label, encoding='utf8')
        (folder / 'midday.csv').write_text(f'code,net_main\n{CODE},{morning}\n', encoding='utf8')
    return summary


def _ft(at, amount, offset=0):
    root = paths.DATA / 'research/flow_257/ftshare'
    root.mkdir(parents=True, exist_ok=True)
    t = datetime.strptime(DAY + at, '%Y-%m-%d%H%M').replace(tzinfo=timezone(timedelta(hours=8)))
    data = dict(query=dict(date='20261209', time=at), ts_nanos=int(t.timestamp()) * 10**9 + offset,
                total=1, rows={'600009.SH': [amount, 0, amount]})
    with gzip.open(root / f'{DAY}-{at}.json.gz', 'wt', encoding='utf-8') as stream:
        json.dump(data, stream)


def test_flows_missing_zero_cross_source_and_timestamp(store):
    _snapshot(DAY, 0, None)
    f = evidence.flows(DAY)[CODE]
    assert f['source'] == '新浪' and f['net'] == 0 and f['pm'] is None
    assert '缺午间档' in f['summary'] and '净额为零' in f['summary'] and 'FTShare 日终缺档' in f['summary']
    _snapshot(DAY, 60, 0)
    f = evidence.flows(DAY)[CODE]
    assert f['pm'] == 60 and '上午零' in f['summary']
    _snapshot(DAY, 60, 10)
    _ft('1130', -45)
    _ft('1530', -80, offset=1)
    f = evidence.flows(DAY)[CODE]
    assert f['ft'] is None and '时点不符' in f['summary']
    _ft('1530', -80)
    f = evidence.flows(DAY)[CODE]
    assert (f['am'], f['pm'], f['ft_am'], f['ft_pm']) == (10, 50, -45, -35)
    assert '日终异号' in f['summary'] and '5% 判定改变' in f['summary']
    (paths.day_dir(DAY) / 'midday_source.txt').write_text('东财', encoding='utf8')
    f = evidence.flows(DAY)[CODE]
    assert '异源' in f['summary'] and f['pm'] is None and f['net'] == 60
    (paths.day_dir(DAY) / 'midday.csv').write_text(f'code,trade_date,net_main\n{CODE},2026-12-10,4\n', encoding='utf8')
    assert '午间档待核' in evidence.flows(DAY)[CODE]['summary']
    assert not evidence.flows('2026-12-08')


def test_decision_float_value_and_same_source_amount(store):
    folder = paths.day_dir(DAY)
    summary = _snapshot(DAY, 60, 20)
    (folder/'market.csv').write_text(f'code,trade_date,net_main,amount,volume,close,turnover\n{CODE},{DAY},60,10000,10,10,2\n')
    (folder/'midday.csv').write_text(f'code,net_main,amount\n{CODE},20,3000\n')
    f = evidence.flows(DAY)[CODE]
    assert f['amAmount'] == 3000 and f['amount'] == 10000 and f['floatEstimate'] == 500000
    (folder/'zt.csv').write_text(f'code,float_mv\n{CODE},499000\n')
    (folder/'summary.json').write_text(json.dumps(dict(summary, zt=1)))
    (folder/'midday_source.txt').write_text('东财', encoding='utf8')
    f = evidence.flows(DAY)[CODE]
    assert f['floatValue'] == 499000 and f['amAmount'] is None


def test_decision_and_replay_compare_snapshot_amounts_independently_of_picks(store):
    _snapshot(DAY, 60, 80)
    folder = paths.day_dir(DAY)
    pd.DataFrame([dict(list='first', code=CODE, name='甲', close=10, amount=2000, net_main=60)]).to_csv(
        folder / 'picks.csv', index=False)
    history = pd.DataFrame([dict(code=CODE, date=DAY, open=10, high=10, low=10, close=10, preclose=10,
                                 volume=10, amount=2000, adj=1.)])
    _ft('1130', 10)
    _ft('1530', -20)
    (folder / 'midday.csv').write_text(f'code,net_main,amount\n{CODE},80,1001\n')
    decision = evidence.flows(DAY)[CODE]
    replay = evidence.replay(DAY, history)
    assert decision['amAmount'] is None and decision['amount'] == 1000
    assert replay['daily'] == 1 and replay['pairs'] == 0
    for row in (decision, replay['flow'][CODE]):
        assert (row['net'], row['am'], row['pm'], row['ft_pm']) == (60, None, None, -30)
        assert '成交额倒退' in row['issue']
    (folder / 'midday.csv').write_text(f'code,net_main,amount\n{CODE},80,1000\n')
    assert evidence.flows(DAY)[CODE]['pm'] == -20
    assert evidence.replay(DAY, history)['pairs'] == 1


def test_three_day_chain_does_not_skip_or_replace_sources(store):
    _snapshot('2026-12-07', 3, 3, '东财')
    _snapshot('2026-12-08', -1, 1, '东财', '2026-12-07')
    _snapshot(DAY, 2, 1, '东财', '2026-12-08')
    f = evidence.flows(DAY)[CODE]
    assert f['days'] == 3 and '合计为正、未逐日为正' in f['summary']
    _snapshot(DAY, 2, 1, '东财', '2026-12-07')
    assert evidence.flows(DAY)[CODE]['days'] == 1
    _snapshot(DAY, 2, 1, '新浪', '2026-12-08')
    assert evidence.flows(DAY)[CODE]['days'] == 1


def test_existing_record_precision_and_same_day_cutoff(store, monkeypatch):
    monkeypatch.setattr(paths, 'BARS', paths.DATA / 'bars.csv.gz')
    summary = _snapshot(DAY, 60, 10)
    _ft('1130', -20)
    _ft('1530', -50)
    _snapshot('2026-12-10', 999, 900)
    picks = pd.DataFrame([dict(list='first', code=CODE, name='样本', close=4.17, amount=1000, net_main=60)])
    picks.to_csv(paths.day_dir(DAY) / 'picks.csv', index=False)
    price = [3.99] * 10 + [4.03] * 4 + [4.04] + [4.01] * 4 + [4.17, 8.81]
    b = pd.DataFrame(dict(code=CODE, date=pd.bdate_range(end='2026-12-10', periods=21).strftime('%Y-%m-%d'),
                          open=price, high=price, low=price, close=price, preclose=price, volume=10, amount=1000, adj=1.))
    bars.save(b)
    cards = trend.cards(b, [CODE], DAY)
    stamp = datetime.fromisoformat(DAY + ' 15:00')
    rec = recommend.build(DAY, summary, {'first': picks}, cards, generated=stamp)
    before = json.dumps(rec)
    early = web_recommend.page(rec, generated=stamp + timedelta(days=1))
    assert 'FTShare 日终尚未到时' in early and '2026-12-10 · 收盘来源' not in early
    assert '4.0420 / 4.0370' in early and '明日按分不符，同式未舍入符合' in early
    assert 'href="决策.html#overview/sh600009"' in early and json.dumps(rec) == before
    late = dict(rec, made=DAY + ' 15:30')
    html = web_recommend.page(late, generated=stamp + timedelta(minutes=30))
    assert '全天异号 1' in html and '5% 判定改变 1' in html
    (paths.day_dir(DAY) / 'midday_source.txt').write_text('东财', encoding='utf8')
    mixed = web_recommend.page(late, generated=stamp + timedelta(hours=1))
    assert '不能按上下午配对' in mixed and '日终可比 1，全天异号 1' in mixed
    assert '0 股次可分段配对' in mixed and '异源，不相减' in mixed
    changed = dict(late, source='东财')
    assert '仅列原记录' in web_recommend.page(changed, generated=stamp + timedelta(hours=1))
    archive = paths.DATA / 'recs' / f'{DAY}.json'
    archive.parent.mkdir(exist_ok=True)
    archive.write_text(before, encoding='utf8')
    assert stock_file.shortlist(DAY)['rows'][CODE]['rank'] == 1
    for invalid in (changed, dict(rec, made='2026-12-10 09:14'), dict(rec, forward=False)):
        archive.write_text(json.dumps(invalid), encoding='utf8')
        assert stock_file.shortlist(DAY) is None
