"""只造公开行情字段；走真实版本归档、证据计算和强度函数。"""
import json

import pandas as pd
import pytest

from ashare import finance_risk as risk, finance_sessions as sessions, sources


DAY = '2026-12-16'


@pytest.fixture
def market(tmp_path, monkeypatch):
    daily = tmp_path / 'daily'
    folder = daily / DAY
    folder.mkdir(parents=True)
    monkeypatch.setattr(sessions, '_DAILY', daily)
    monkeypatch.setattr(sessions, '_STORE', tmp_path / 'archive')
    (folder / 'summary.json').write_text(json.dumps(dict(day=DAY, flow_source='新浪', zt=1)), encoding='utf-8')
    for file in ('source.txt', 'midday_source.txt'):
        (folder / file).write_text(sources.SINA_SOURCE, encoding='utf-8')
    pd.DataFrame([dict(code='sh600000', close=10., float_mv=8000000.)]).to_csv(folder / 'zt.csv', index=False)

    def build(**changes):
        row = dict(code='sh600000', name='甲', trade_date=DAY, close=10., preclose=9.5, low=9.5,
                   high=10., open=9.6, volume=100, turnover=2., amount=98000., pct=5.26,
                   vol_ratio=1., industry='银行', net_main=9800.)
        row.update(changes)
        frame = pd.DataFrame([row, dict(row, code='sz000001')])
        frame.to_csv(folder / 'market.csv', index=False)
        frame[['code', 'name', 'pct', 'trade_date']].assign(amount=40000., net_main=-1000.).to_csv(folder / 'midday.csv', index=False)
        item = sessions.import_sessions()[DAY]
        return risk.read_risk(DAY, item['revision'])

    return folder, build


def test_production_strength_prefers_pool_and_uses_lots_and_percentage_points(market):
    _, build = market
    f = build()
    assert f.floatEstimate.eq(5000000.).all()
    assert f.floatValue.dropna().to_dict() == {'sh600000': 8000000.}
    assert f.cap_basis.to_dict() == {'sh600000': 'pool', 'sz000001': 'estimate'}
    assert f.net_to_amount.eq(.1).all()
    assert f.loc['sh600000', 'net_to_float'] == .001225
    assert f.loc['sz000001', 'net_to_float'] == .00196
    assert f.am.eq(-1000.).all() and f.pm.eq(10800.).all()


@pytest.mark.parametrize('turnover', [0, -1, 101, None, float('inf'), .0025])
def test_no_fabricated_estimate_on_bad_turnover(market, turnover):
    _, build = market
    f = build(turnover=turnover)
    assert f.floatEstimate.isna().all() and f.estimate_status.eq('invalid_turnover').all()
    assert pd.isna(f.loc['sz000001', 'net_to_float'])
    assert f.loc['sh600000', 'net_to_float'] == .001225


@pytest.mark.parametrize('change', [dict(volume=10000), dict(amount=9.8), dict(close=0), dict(close=float('inf'))])
def test_shares_as_lots_or_bad_price_amount_cannot_drive_strength(market, change):
    _, build = market
    f = build(**change)
    assert f.floatEstimate.isna().all()
    assert f[['net', 'net_to_amount', 'net_to_float', 'am', 'pm']].isna().all().all()


@pytest.mark.parametrize('net', [98001, -98001, None, float('inf')])
def test_reject_polluted_net_even_with_disclosed_cap(market, net):
    _, build = market
    f = build(net_main=net)
    assert f.loc['sh600000', 'floatValue'] == 8000000.
    assert f[['net', 'net_to_amount', 'net_to_float', 'am', 'pm']].isna().all().all()


def test_source_and_pool_evidence_boundaries(market):
    folder, build = market
    (folder / 'midday_source.txt').write_text('东财', encoding='utf-8')
    (folder / 'summary.json').write_text(json.dumps(dict(day=DAY, flow_source='新浪', zt=2)), encoding='utf-8')
    f = build(net_main=0)
    assert f.floatValue.isna().all() and f.net_to_float.eq(0).all()
    assert f.split_status.eq('source_conflict').all() and f[['am', 'pm']].isna().all().all()
    (folder / 'source.txt').unlink()
    (folder / 'summary.json').write_text(json.dumps(dict(day=DAY, zt=1, pool_missing=['zt'])), encoding='utf-8')
    unknown = build()
    assert unknown.net_status.eq('unknown_source').all() and unknown.floatValue.isna().all()
    assert unknown[['net', 'net_to_amount', 'net_to_float']].isna().all().all()


def test_rounding_half_lot_and_half_yuan(market):
    _, build = market
    assert build(amount=100500.5).estimate_status.eq('ok').all()
    assert build(amount=100500.51).estimate_status.eq('unit_mismatch').all()
