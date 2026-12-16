import json
from datetime import datetime

import pandas as pd
import pytest

from ashare import bars, daily, duel, factor_data, factors, paths, sources, web_factors, web_history
from helpers import make_bars, trading_days
from test_duel import _at, _collect, _seal, _submit
from test_user_picks import A, B, C, D, DAYS, inbox, store  # noqa: F401


def test_long_direction_requires_same_window_and_finite_net(tmp_path,monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path)
    folder=tmp_path/'research'/'factor-study'/'income'
    folder.mkdir(parents=True)
    rows = [dict(signal='2020-03-31',first='2020-04-01',last='2023-03-31',method=name,stress=stress,net=net)
            for name,net in [('红利加低波',.2),('上证红利ETF',.1)] for stress in [1,2]]
    data = pd.DataFrame(rows)
    data.assign(period='全期',last='2026-12-11').to_csv(folder/'returns.csv',index=False)
    data.to_csv(folder/'rolling.csv',index=False)
    assert '1 个不同月份' in web_factors.direction()
    assert not web_factors.direction('2026-12-10')
    for key,value in [('last','2023-03-30'),('signal','2020-03-30'),('net',float('inf'))]:
        bad = data.copy()
        bad.loc[0,key] = value
        bad.to_csv(folder/'rolling.csv',index=False)
        assert not web_factors.direction()
    data.assign(last='2027-03-31').to_csv(folder/'rolling.csv',index=False)
    assert not web_factors.direction()


def sample(**kw):
    return dict(date=DAYS[0], code=A, list='first', first_seal='09:59', breaks=0, seal_fund=10,
                amount=100, net_main=5, net_am=-1, net_pm=6, mood='偏强', buy=1, exit='收盘卖',
                day1=.02, d2=.03, d3=.04) | kw


def marked(rows):
    x = pd.DataFrame(rows)
    flags = factors.flags(x)
    flags[factor_data.OUTCOMES] = x[factor_data.OUTCOMES]
    return flags


def test_thresholds_missing_and_reverse_controls():
    x = marked([sample(), sample(first_seal='10:00', breaks=None, net_am=7, net_pm=-2),
                sample(net_am=0, net_pm=5, amount=0, first_seal=None), sample(net_am=None, net_pm=None),
                sample(net_am=3, net_pm=2, list='breakout', vol_x=3)])
    assert x.early.fillna(-1).tolist() == [1, 0, -1, 1, -1]
    assert x.reverse.fillna(-2).tolist() == [1, 0, -1, -2, -1]
    assert x.loc[0, ['seal', 'strong', 'steady', 'early_steady']].tolist() == [1] * 4
    assert pd.isna(x.loc[1, 'steady']) and pd.isna(x.loc[1, 'early_steady'])
    assert pd.isna(x.loc[2, 'strong']) and x.loc[4, 'surge'] == 1


def test_only_same_day_and_list_are_paired_and_cash_waits_until_maturity():
    rows = [sample(d2=.1), sample(d2=.2), sample(first_seal='10:30', d2=.05),
            sample(list='ladder', d2=-.1), sample(list='ladder', first_seal='14:30', d2=.1),
            sample(date=DAYS[1], d2=.2, mood='偏弱'),
            sample(date=DAYS[1], first_seal='10:30', buy=0, exit='开盘涨停，买不进', d2=None, mood='偏弱'),
            sample(date=DAYS[1], buy=0, exit='次日停牌，买不进', d2=None, mood='偏弱'),
            sample(date=DAYS[2], d2=.5), sample(date=DAYS[2], list='ladder', first_seal='10:00', d2=-.5),
            sample(date=DAYS[3], buy=0, exit='开盘涨停，买不进', d2=None)]
    result = factors.study(DAYS[:5], marked(rows))['series']['early']['all']['d2']
    assert result['cash'] == 1 and result['hit']['n'] == 5 and result['base']['n'] == 4
    assert result['hit']['median'] == .2 and result['hit']['worst'] == -.1
    assert result['base']['win'] == .5
    assert result['pair']['days'] == 2
    assert result['moods']['偏强']['diff'] == pytest.approx(-.05)
    assert result['pair']['diff'] == pytest.approx(.075)
    assert not result['windows']


def test_rolling_uses_market_calendar_and_non_overlapping_reference():
    days = trading_days(120)
    rows = [sample(date=d, first_seal=t, d2=ret) for d in days[60:-2]
            for t, ret in [('09:30', -.02 if d >= days[-20] else .03), ('14:00', 0.)]]
    r = factors.study(days, marked(rows))['series']['early']['all']['d2']
    assert r['windows'][20]['days'] == 18 and r['windows'][60]['days'] == 58
    assert r['windows'][120]['days'] == 58 and r['windows']['prior']['days'] == 40
    assert r['state'] == '由正转负' and r['line'][-2:] == [None, None]


def test_intraday_source_and_three_day_chain(store):
    for i, day in enumerate(DAYS[:3]):
        folder = paths.day_dir(day)
        folder.mkdir(parents=True)
        s = dict(day=day, previous_day=DAYS[i - 1] if i else None, flow_source='东财')
        (folder / 'summary.json').write_text(json.dumps(s), encoding='utf-8')
        (folder / 'source.txt').write_text('东财', encoding='utf-8')
        pd.DataFrame([dict(code=A, net_main=[-1, 5, 5][i], trade_date=day)]).to_csv(folder / 'market.csv', index=False)
    pd.DataFrame([dict(code=A, net_main=-1)]).to_csv(folder / 'midday.csv', index=False)
    x = pd.DataFrame([sample()])
    factor_data._flows(x, day, s, DAYS[:2])
    assert x.min3.iloc[0] == -1 and x.net_pm.iloc[0] == 6
    (folder / 'midday_source.txt').write_text(sources.SINA_SOURCE, encoding='utf-8')
    factor_data._flows(x, day, s, DAYS[:2])
    assert x.net_main.iloc[0] == 5 and pd.isna(x.net_pm.iloc[0])
    x = pd.DataFrame([sample(net_main=99)])
    factor_data._flows(x, day, s, DAYS[:2])
    assert pd.isna(x.net_main.iloc[0]) and pd.isna(x.min3.iloc[0])


def test_factor_split_rechecks_amount_and_midday_receipt(store):
    day = DAYS[0]
    folder = paths.day_dir(day)
    folder.mkdir(parents=True)
    (folder / 'source.txt').write_text('东财', encoding='utf-8')
    (folder / 'midday_source.txt').write_text('东财', encoding='utf-8')
    pd.DataFrame(dict(code=[A, B], net_main=5, trade_date=day, amount=50)).to_csv(folder / 'market.csv', index=False)
    pd.DataFrame(dict(code=[B, A], net_main=7, amount=[50, 51])).to_csv(folder / 'midday.csv', index=False)
    picks = pd.DataFrame([sample(code=c, net_am=7, net_pm=-2) for c in (A, B)])
    x = picks.copy()
    factor_data._flows(x, day, dict(day=day), [])
    assert x.net_main.tolist() == [5, 5]
    assert x.loc[0, ['net_am', 'net_pm']].isna().all()
    assert x.loc[1, ['net_am', 'net_pm']].tolist() == [7, -2]
    (folder / 'midday.sha256').write_text('invalid', encoding='utf-8')
    factor_data._flows(picks, day, dict(day=day), [])
    assert picks.net_main.tolist() == [5, 5] and picks[['net_am', 'net_pm']].isna().all().all()


def test_forward_is_timed_first_write_without_outcomes_or_next_auction(tmp_path):
    reg = dict(through=DAYS[0], version='v1')
    day = DAYS[1]
    x = pd.DataFrame([sample(date=day, auction_pct=3), sample(date=day, code=B, first_seal='14:10', d2=-.01)])
    flags = factors.flags(x)
    args = tmp_path, reg, DAYS[:2], flags, x
    assert factors.forward(*args, _at(DAYS[2], '09:15'), [])['locked'] == 0
    assert factors.forward(*args, _at(day, '14:59'), [])['locked'] == 0
    assert factors.forward(*args, _at(day, '15:01'), [])['locked'] == 1
    saved = json.loads((tmp_path / f'{day}.json').read_text(encoding='utf-8'))
    assert not set(saved['rows'][0]).intersection(['d2', 'day1', 'gap', 'bid'])
    flags['early'] = 0
    result = factors.forward(tmp_path, reg, DAYS[:4], flags, x, _at(DAYS[3], '18:00'), [])
    assert result['series']['early']['all']['d2']['pair']['diff'] == pytest.approx(.04)
    assert result['locked'] == 1 and result['series']['gap']['all']['known'] == 0


def test_reconstruction_cuts_off_later_prices_and_does_not_infer_zero_breaks(store, monkeypatch):
    monkeypatch.setattr(paths, 'BARS', paths.DATA / 'bars.csv.gz')
    frame = make_bars(A, [10.] * 32 + [11., 11., 12.1])
    bars.save(frame)
    days, x = factor_data.rebuild(frame.date.iloc[-2])
    assert len(x) == 1 and days[-1] == frame.date.iloc[-2]
    assert pd.isna(x.d2.iloc[0]) and x.day1.iloc[0] == 0 and pd.isna(factors.flags(x).steady.iloc[0])


def test_attribution_needs_verified_reveal_and_same_inputs(inbox, monkeypatch):
    day, at = DAYS[0], _at(DAYS[0], '19:00')
    public = _seal()
    raw = pd.DataFrame([sample(code=c, list=group, close=10, net_main=net, net_am=None,
                               net_pm=-1 if c == B else None, seal_fund=200, first_seal=None,
                               breaks=None, boards=None, turnover=None, vol_x=None, drawdown=None, d2=r)
                        for c, group, net, r in [(A, 'ladder', 20, .06), (B, 'ladder', 10, .03),
                                                  (C, 'first', -1, .03), (D, 'first', 8, -.02)]])
    flags = factors.flags(raw)
    def study():
        return factors.attribution(duel.review(raw, at), raw, flags)
    assert study()['waiting'] == 1 and study()['revealed'] == 0
    _submit(inbox, public, [A, B, C], _at(day, '18:00'))
    assert _collect(inbox, at) == 1 and duel.reveal(print, at) == 1
    monkeypatch.setattr(duel, '_choose', lambda *_: pytest.fail('已揭晓不应重新选'))
    result = study()['d2']
    assert result['count'] == 1 and result['diff'] == pytest.approx(.02)
    assert result['groups']['both']['contribution'] == pytest.approx(-.01)
    assert sum(g['contribution'] for g in result['groups'].values()) == pytest.approx(.02)
    assert result['factors']['strong']['mine'] == {'n': 3, 'hit': 2}
    assert result['factors']['strong']['machine'] == {'n': 2, 'hit': 2}
    raw.loc[0, 'amount'] = 101
    assert study()['revised'] == 1 and study()['d2']['count'] == 0


def test_research_shared_without_private_duel_and_refresh_failure_preserves_page(store, monkeypatch):
    paths.REPORTS.mkdir(parents=True)
    page = paths.REPORTS / '因子研究.html'
    assert '因子' not in daily._pages()
    page.write_text('已验证', encoding='utf-8')
    local = web_history.history_page([], {}, datetime.now())
    (paths.REPORTS / '历史.html').write_text(local, encoding='utf-8')
    pages = daily._pages()
    assert pages['因子'] == '已验证'
    assert 'href="因子研究.html" data-v="因子"' in pages['历史']
    assert 'id="duel"' in local and 'id="duel"' not in pages['历史']
    paths.DATA.mkdir(parents=True, exist_ok=True)
    for name in ('bars.csv.gz', 'track.csv'):
        (paths.DATA / name).touch()
    def fail():
        raise ValueError('测试中断')
    monkeypatch.setattr(factors, 'build', fail)
    errors = []
    assert not daily.write_factor_page(errors.append) and '测试中断' in errors[0]
    assert page.read_text(encoding='utf-8') == '已验证'


def test_shared_page_excludes_personal_attribution(store):
    paths.REPORTS.mkdir(parents=True, exist_ok=True)
    page = paths.REPORTS / '因子研究.html'
    page.write_text('<script id="factor-data" type="application/json">{"match":{"mine":"私有对照"},"archive":{"end":"2026-12-14"}}</script>', encoding='utf8')
    public = daily._pages()['因子']
    assert '私有对照' not in public and '2026-12-14' in public and '私有对照' in page.read_text('utf8')
