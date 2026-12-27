import gzip
import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pandas as pd
import pytest

from ashare import lens_flow, paths, sources


DAYS = ['2026-12-07', '2026-12-08', '2026-12-09', '2026-12-10']
CODES = ['sh600000', 'sh600001', 'sh600002', 'sh600003', 'sh600004']


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    market = {}
    for day in DAYS:
        root = paths.day_dir(day)
        root.mkdir(parents=True)
        close = pd.DataFrame(dict(code=CODES, name='样本', close=10, pct=[-1, 1, 1, 1, 1],
                                  amount=1_000_000, net_main=[100000, -20000, 0, 1000, 2_000_000], trade_date=day))
        close.to_csv(root / 'market.csv', index=False)
        mid = close.assign(amount=500000, net_main=[-20000, 10000, 0, 600000, 1000])
        mid.to_csv(root / 'midday.csv', index=False)
        (root / 'source.txt').write_text('东财', encoding='utf8')
        (root / 'midday_source.txt').write_text('东财', encoding='utf8')
        (root / 'summary.json').write_text(json.dumps(dict(day=day, flow_source='东财')), encoding='utf8')
        market[day] = dict(rows={c: ['样本', '行业', 1, 10] for c in CODES})
    prices = {c: [10, 11, 11, 110] if i == 0 else [10] * 4 for i, c in enumerate(CODES)}
    return dict(dates=DAYS, market=market, price=prices), dict(day=DAYS[2], stocks=dict.fromkeys(CODES))


def _ft(day, at, value, *, bad_stamp=False):
    root = paths.DATA / 'research' / 'flow_257' / 'ftshare'
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.strptime(day + at, '%Y-%m-%d%H%M').replace(tzinfo=timezone(timedelta(hours=8)))
    rows = {c[2:] + '.SH': [value, value, 0] for c in CODES}
    raw = dict(query=dict(date=day.replace('-', ''), time=at), ts_nanos=0 if bad_stamp else int(stamp.timestamp()) * 10**9,
               total=len(rows), rows=rows)
    with gzip.open(root / f'{day}-{at}.json.gz', 'wt', encoding='utf8') as f:
        json.dump(raw, f)


def test_same_source_units_gaps_and_maturity(inputs):
    data, desk = inputs
    result = lens_flow.build(data, desk)
    json.dumps(result, allow_nan=False)
    stock = result['byCode'][CODES[0]]
    assert set(stock) == {'title', 'summary', 'tables', 'metrics', 'notes'}
    assert all(word in stock['summary'] for word in ['+10.00 万元', '+10.00%', '价跌净流入', '出转入', '连续同向 3 日'])
    assert CODES[-1] not in result['byCode']
    assert result['byCode'][CODES[2]]['title'] == '净额为零'
    assert result['tables'][0]['rows'][0] == [DAYS[2], '东财', 2, 1, 1, 2, 1, 1]
    assert [r for r in result['tables'][2]['rows'] if r[1] == '净流入占比≥5%'] == [['东财', '净流入占比≥5%', '1 日', 2, 2, 6, '+5.00']]
    assert result['tables'][3]['rows'][0][2:] == ['4/5', '3/4', '—']
    del data['market'][DAYS[1]]
    assert '连续同向' not in lens_flow.build(data, desk)['byCode'][CODES[0]]['summary']


def test_undated_noon_needs_matching_proof_and_keeps_close(inputs):
    data, desk = inputs
    day = desk['day']
    noon = paths.day_dir(day) / 'midday.csv'
    table = pd.read_csv(noon).drop(columns='trade_date')
    table.loc[0, 'net_main'] = 10
    table.to_csv(noon, index=False)
    close = noon.with_name('market.csv')
    quotes = pd.read_csv(close)
    quotes.loc[0, 'net_main'] = 50
    quotes.to_csv(close, index=False)
    proof = noon.with_suffix('.sha256')
    digest = sha256(noon.read_bytes()).hexdigest()
    for stamp in (None, f'{DAYS[0]} {digest}', f'{day} {"0" * 64}'):
        if stamp:
            proof.write_text(stamp, encoding='utf8')
        result = lens_flow.build(data, desk)
        assert result['byCode'][CODES[0]]['title'] == '净流入'
        assert '两段流入' not in result['byCode'][CODES[0]]['summary']
        assert result['tables'][0]['rows'][0][-2:] == ['—', '—']
        assert '日期' in result['tables'][3]['rows'][0][3]
    proof.write_text(f'{day} {digest}', encoding='utf8')
    _, frames = lens_flow._frames(day, data['market'][day]['rows'], pd.Series(dtype=str))
    assert frames['东财'].loc[CODES[0], ['net', 'am', 'pm']].tolist() == [50, 10, 40]
    assert frames['东财'].loc[CODES[2], ['am', 'pm']].tolist() == [0, 0]


def test_mixed_source_and_intraday_archive(inputs):
    data, desk = inputs
    day = desk['day']
    root = paths.day_dir(day)
    (root / 'midday_source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    _ft(day, '1130', -10000)
    _ft(day, '1430', 30000)
    _ft(day, '1530', 50000)
    result = lens_flow.build(data, desk)
    assert '出转入' not in result['byCode'][CODES[0]]['summary']
    coverage = result['tables'][3]['rows']
    assert any(r[:2] == [day, '东财'] and '异源' in r[3] for r in coverage)
    assert [day, 'FT全档', '5/5', '5/5', '5'] in coverage
    assert result['byCode'][CODES[-1]]['metrics'] == [['尾盘净额', '+2.00 万元']]
    _ft(day, '1430', 30000, bad_stamp=True)
    assert lens_flow.build(data, desk)['byCode'][CODES[-1]]['metrics'] == []


def test_afternoon_speed_turnover_price_and_paired_increment(inputs):
    data, desk = inputs
    for day in DAYS:
        noon = paths.day_dir(day) / 'midday.csv'
        pd.read_csv(noon).assign(pct=[-2, 0, 0, -1, 0], amount=400000).to_csv(noon, index=False)
    # 第一天 3 只午后上涨，次日涨幅 10%、0%、0%；叠加净流入后只剩第一只。
    # 第二天三只次日都不涨；第三天没有到期价格。第四天的涨幅不能混入。
    day = desk['day']
    _, frames = lens_flow._frames(day, data['market'][day]['rows'], pd.Series(dtype=str))
    f = frames['东财']
    assert f.at[CODES[0], 'pm_per_minute'] == 1000
    assert f.at[CODES[0], 'pm_share'] == 20
    assert f.at[CODES[0], 'pm_price_pct'] == pytest.approx(100 / 98)
    assert f.at[CODES[1], 'pm_per_minute'] == -250
    assert f.at[CODES[2], 'pm_share'] == 0 and pd.isna(f.at[CODES[3], 'pm_share'])
    result = lens_flow.build(data, desk)
    assert result['tables'][-1]['rows'] == [['东财', '1 日', 2, 6, 2, '+1.67%', '+5.00%', '+3.33']]
    assert result['byCode'][CODES[0]]['metrics'][0][1] == '+1,000.00 元/分钟'
    assert result['byCode'][CODES[3]]['metrics'] == []
    for day in DAYS[:3]:
        (paths.day_dir(day) / 'midday_source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    assert lens_flow.build(data, desk)['tables'][-1]['rows'] == []


def test_price_gap_and_changed_quote_provider_do_not_become_zero(inputs):
    data, desk = inputs
    day = desk['day']
    folder = paths.day_dir(day)
    noon = folder / 'midday.csv'
    pd.read_csv(noon).assign(pct=[None, -100, 0, 0, 0]).to_csv(noon, index=False)
    result = lens_flow.build(data, desk)
    assert result['byCode'][CODES[0]]['metrics'][-1] == ['午后价格变化', '待核']
    assert result['byCode'][CODES[1]]['metrics'][-1] == ['午后价格变化', '待核']
    (folder / 'source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    (folder / 'midday_source.txt').write_text(sources.EM_SINA_SOURCE, encoding='utf8')
    (folder / 'summary.json').write_text(json.dumps(dict(day=day, flow_source='新浪')), encoding='utf8')
    result = lens_flow.build(data, desk)
    assert result['byCode'][CODES[0]]['metrics'] == []
    assert '新浪净额' in result['byCode'][CODES[0]]['summary']


def test_reject_wrong_source_and_date(inputs):
    data, desk = inputs
    root = paths.day_dir(desk['day'])
    (root / 'source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    result = lens_flow.build(data, desk)
    assert not result['byCode']
    assert '摘要来源不符' in str(result['tables'][3])
    f = pd.read_csv(root / 'market.csv').assign(trade_date=DAYS[0])
    f.to_csv(root / 'market.csv', index=False)
    assert not lens_flow.build(data, desk)['byCode']


def test_sector_continuity_uses_dated_members(inputs):
    data, desk = inputs
    root = paths.DATA / 'research' / 'model-lab' / 'sources' / 'bao'
    root.mkdir(parents=True)
    pd.DataFrame(dict(code=['sh.' + c[2:] for c in CODES], industry='J66货币金融服务',
                      updateDate='2026-12-01', industryClassification='证监会行业分类')).to_csv(root / '2026-12-02.csv', index=False)
    for day, net in zip(DAYS, [100000, -100000, 100000]):
        _ft(day, '1530', net)
    table = lens_flow.build(data, desk)['tables'][1]
    assert [desk['day'], 'FT全档', '行业 66', 5, '+10.00%', '入→出→入（5 只）', '0/5', '0/5'] in table['rows']
