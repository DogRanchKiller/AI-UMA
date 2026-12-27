"""日常快照：断批、报价时点、跨次补缺和资金口径。"""
from datetime import date, timedelta

import pandas as pd
import pytest

from ashare import bars, daily, paths, recap, scout, sources, viz, web
from test_daily import CODES, TODAY, _at, _pool_has, _snap, _use, env
from test_sources import qq


def _quote(code, at):
    fields = ['1'] * 51
    fields[1:4] = ['甲', code[2:], '10']
    fields[4:7] = ['10', '10', '3000']
    fields[30] = TODAY.strftime('%Y%m%d') + at
    fields[32:36] = ['0', '10', '10', '10/3000/30000000']
    return f'v_{code}="{"~".join(fields)}";'


def _flow(frame, values):
    return frame[['code', 'close', 'amount']].rename(columns={'close': 'flow_close', 'amount': 'flow_amount'}).assign(
        net_main=values)


@pytest.mark.parametrize('mixed', [False, True])
def test_close_preserves_row_quote_clock_through_archive_and_universe(env, monkeypatch, qq, mixed):
    # 首板与非候选的报价各有自己的秒数。东财 f297 只含日期。
    first, other, east = CODES
    today = str(TODAY)
    quotes = _quote(first, '150003').replace('~10~10~10~3000~', '~11~10~10~3000~').replace(
        '~0~10~10~10/3000/', '~10~11~10~11/3000/') + _quote(other, '150009') + _quote(east, '150011')
    qq[0].append((200, quotes))
    em = dict(f12=east[2:], f13=1, f14='丙', f2=10, f3=0, f17=10, f15=10, f16=10, f18=10,
              f5=3000, f6=30000000, f8=1, f10=1, f62=0, f100='银行', f297=TODAY.strftime('%Y%m%d'))
    monkeypatch.setattr(sources, '_ulist', lambda _: [em] if mixed else [])
    monkeypatch.setattr(sources.board, 'all_secids', lambda: ['1.600001'])
    _pool_has(monkeypatch, TODAY, _snap())
    if not mixed:
        monkeypatch.setattr(sources, 'sina_flow', lambda: _flow(_snap().assign(close=[11,10,10]), [0,0,0]))
    daily.close(now=_at(TODAY, 15, 40))
    folder = paths.day_dir(today)
    saved = pd.read_csv(folder/'market.csv').set_index('code')
    assert len(qq[1]) == 1 and saved.at[first, 'available_at'] == today+'T15:00:03+08:00'
    assert saved.at[first, 'quote_source'] == '腾讯'
    scan = scout.build(today)
    universe = scan['universe']
    assert universe[other]['available_at'] == today+'T15:00:09+08:00'
    assert universe[other]['quote_source'] == '腾讯'
    candidates = {row['code']: row for row in scan['research']['candidates']}
    assert other not in candidates
    facts = {s['kind']: s for s in candidates[first]['sources']}
    assert facts['行情']['visible'] == universe[first]['available_at'] == today+'T15:00:03+08:00'
    assert facts['行情']['source'] == '腾讯' and facts['行情']['time_basis'] == '供应商逐股报价时刻'
    if mixed:
        assert saved.at[east, 'quote_source'] == '东财' and pd.isna(saved.at[east, 'available_at'])
        assert not {'available_at','quote_source'} & universe[east].keys()
    else:
        assert facts['全天净额']['source'] == '新浪' and facts['全天净额']['fact'] == 0
        assert facts['全天净额']['visible'] == ''


@pytest.mark.parametrize('error', [{'rc': 1, 'data': None}, {'rc': 7, 'data': {'diff': []}},
                                   {'rc': 0, 'data': None}, {'rc': 0, 'data': {}}, {'rc': 0, 'data': {'diff': [None]}}])
def test_business_error_at_95_percent_still_checks_backup(env, monkeypatch, error):
    codes = [f'sh{600000+i}' for i in range(20)]

    def reply(url, params):
        num = params['secids'][2:]
        if num == '600019':
            return error
        row = {**dict.fromkeys(sources.SNAP_FIELDS, 1), 'f12': num, 'f14': '甲', 'f297': TODAY.strftime('%Y%m%d')}
        return {'rc': 0, 'data': {'diff': [row]}}

    monkeypatch.setattr(sources, 'get_json', reply)
    monkeypatch.setattr(sources, 'BATCH', 1)
    monkeypatch.setattr(sources.board, 'all_secids', lambda: ['1.' + c[2:] for c in codes])
    monkeypatch.setattr(daily, 'load_info', lambda: pd.DataFrame({'code': codes}))
    monkeypatch.setattr(sources, 'snapshot_qq', lambda _: _snap().iloc[:1].assign(code=codes[-1]))
    frame, src = daily.take_snapshot(TODAY)
    assert src == '东财' and frame.code.tolist() == codes
    assert frame.net_main.count() == 19 and pd.isna(frame.net_main.iloc[-1])
    monkeypatch.setattr(sources, 'get_json', lambda *_: {'rc': 0, 'data': {'diff': []}})
    assert sources.snapshot(['1.600000']).empty


@pytest.mark.parametrize('matched', [0, 1, 49])
def test_one_eastmoney_quote_does_not_suppress_verified_sina(env, monkeypatch, matched):
    codes = [f'sh{600000+i}' for i in range(50)]
    market = pd.concat([_snap().iloc[:1]]*50, ignore_index=True).assign(code=codes, net_main=float('nan'))
    em = market.iloc[:1].assign(net_main=123)
    em.attrs['partial'] = True
    _use(monkeypatch, em)
    monkeypatch.setattr(daily, 'load_info', lambda: market[['code']])
    monkeypatch.setattr(sources, 'snapshot_qq', lambda _: market)
    flow = _flow(market, [None] * (50-matched) + [0] * matched)
    monkeypatch.setattr(sources, 'sina_flow', lambda: flow)
    frame, src = daily.take_snapshot(TODAY)
    assert frame.code.tolist() == codes
    if matched > 1:
        assert src == sources.SINA_SOURCE and pd.isna(frame.net_main.iloc[0])
        assert frame.net_main.iloc[1:].eq(0).all()
    else:
        assert src == '东财' and frame.net_main.dropna().tolist() == [123]


@pytest.mark.parametrize('window,valid,invalid', [(daily.MIDDAY_WINDOW, '113000', '112959'),
                                                 (daily.MIDDAY_WINDOW, '125959', '130000'),
                                                 (daily.CLOSE_WINDOW, '150000', '145959'),
                                                 (daily.CLOSE_WINDOW, '150010', '156001')])
def test_qq_time_filtered_before_join_and_coverage(env, monkeypatch, qq, window, valid, invalid):
    _use(monkeypatch, _snap().iloc[:1])
    reply = _quote(CODES[1], invalid) + _quote(CODES[2], '092501')
    qq[0].append((200, reply + _quote(CODES[1], valid)))
    if window == daily.MIDDAY_WINDOW:
        qq[0].append((200, reply))
    qq[0].append((200, reply))
    frame, _ = daily.take_snapshot(TODAY, True, window)
    assert set(frame.code) == set(CODES[:2])
    assert set(bars.from_snapshot(frame, TODAY).code) == set(CODES[:2])
    with pytest.raises(ValueError, match='只有 1 只'):
        daily.take_snapshot(TODAY, True, window)


def test_timed_tencent_keeps_good_batches_around_failure(env, monkeypatch, qq):
    codes = [f'sh{600000+i}' for i in range(121)]
    _use(monkeypatch, pd.DataFrame())
    monkeypatch.setattr(daily, 'load_info', lambda: pd.DataFrame({'code': codes}))
    qq[0].extend([(200, ''.join(_quote(c, '150001') for c in codes[:60]))] + [(503, '')]*3
                 + [(200, _quote(codes[-1], '150002'))])
    snap, src = daily.take_snapshot(TODAY)
    assert src == sources.QQ_SOURCE and snap.code.tolist() == [*codes[:60], codes[-1]]


@pytest.mark.parametrize('noon, at, later', [(True, '113500', '113501'), (False, '154000', '154001')])
def test_tencent_must_be_available_at_snapshot_time(env, monkeypatch, qq, noon, at, later):
    _use(monkeypatch, _snap().iloc[:1])
    qq[0].append((200, _quote(CODES[1], later) + _quote(CODES[2], at)))
    if noon:
        # 补询仍返回晚一秒的报价，不能越过本次快照的截止时刻。
        qq[0].append((200, _quote(CODES[1], later)))
        daily.midday(clock=lambda: _at(TODAY, 11, 35))
        assert len(qq[1]) == 2 and set(qq[1][1]) == {CODES[0], CODES[1]}
    else:
        _pool_has(monkeypatch, TODAY, _snap())
        monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
        monkeypatch.setattr(daily, '_request_refresh', lambda: None)
        daily.close(now=_at(TODAY, 15, 40))
    saved = daily._read_csv(paths.day_dir(TODAY) / ('midday.csv' if noon else 'market.csv'))
    assert set(saved.code) == {CODES[0], CODES[2]}
    assert saved.net_main.dropna().tolist() == [5e7]


def test_only_flow_missing_checks_sina_without_refetching_quotes(env, monkeypatch):
    _use(monkeypatch, _snap(net=(10, None, None)))
    monkeypatch.setattr(sources, 'snapshot_qq', lambda _: pytest.fail('行情已齐'))
    monkeypatch.setattr(sources, 'sina_flow', lambda: _flow(_snap(), [float('inf'), 2, 0]))
    frame, src = daily.take_snapshot(TODAY)
    assert src == sources.SINA_SOURCE and pd.isna(frame.net_main.iloc[0])
    assert frame.net_main.dropna().tolist() == [2, 0]


@pytest.mark.parametrize('rerun', [False, True])
@pytest.mark.parametrize('window, typical, expected, reason', [
    (daily.CLOSE_WINDOW, 21, '东财', '达到主板合计 95% 门槛'),
    (daily.CLOSE_WINDOW, 22, sources.SINA_SOURCE, '东财未达主板合计'),
    (daily.MIDDAY_WINDOW, 21, sources.SINA_SOURCE, '新浪有效覆盖更多'),
])
def test_main_board_flow_threshold_after_exclusions(env, monkeypatch, rerun, window, typical, expected, reason):
    codes = [f'sh{600000+i}' for i in range(typical)]
    market = pd.concat([_snap().iloc[:1]] * 21, ignore_index=True).assign(
        code=codes[:21], name=['甲'] * 20 + ['*ST乙'], net_main=[0] + [-1] * 18 + [None, 5])
    saved = None
    if rerun:
        saved = market.assign(net_main=[0] + [None] * 20)
        market.loc[0, 'net_main'] = None
    _use(monkeypatch, market)
    monkeypatch.setattr(daily, 'load_info', lambda: pd.DataFrame({'code': codes}))
    monkeypatch.setattr(sources, 'snapshot_qq', lambda _: pytest.fail('行情够数'))
    monkeypatch.setattr(sources, 'sina_flow', lambda: _flow(market, [-2] * 21))
    frame, src = daily.take_snapshot(TODAY, True, window, saved)
    if rerun:
        frame, src, _ = daily._best_snapshot(frame, src, saved, '东财', typical, closing=window == daily.CLOSE_WINDOW)
    assert src == expected
    if expected == '东财':
        assert frame.net_main.iloc[:19].tolist() == [0] + [-1] * 18
        assert pd.isna(frame.net_main.iloc[19])
    else:
        assert frame.net_main.eq(-2).all()
    log = paths.LOG.read_text(encoding='utf-8')
    assert f'东财有效 19/{typical-1} 只，新浪有效 20/{typical-1} 只' in log and reason in log


@pytest.mark.parametrize('rerun', [False, True])
@pytest.mark.parametrize('excluded', ['ST乙', '退市乙', 'N乙', 'C乙'])
def test_ineligible_flow_cannot_win_a_tie(env, monkeypatch, rerun, excluded):
    market = _snap(net=(0, None, float('-inf'))).assign(name=['甲', excluded, '丙'])
    saved = market.assign(net_main=[None, None, None]) if rerun else None
    _use(monkeypatch, market)
    monkeypatch.setattr(sources, 'sina_flow', lambda: _flow(market, [float('inf'), 6, -2]))
    frame, src = daily.take_snapshot(TODAY, saved=saved)
    if rerun:
        frame, src, _ = daily._best_snapshot(frame, src, saved, '东财', 3)
    assert src == '东财' and frame.net_main.dropna().tolist() == [0]
    assert '有效覆盖相同，优先东财' in paths.LOG.read_text(encoding='utf-8')


def test_rerun_without_info_keeps_recent_market_size(env, monkeypatch):
    codes = [f'sh{600000+i}' for i in range(21)]
    market = pd.concat([_snap().iloc[:1]] * 20, ignore_index=True).assign(code=codes[:20], net_main=[-1] * 19 + [None])
    saved = market.assign(net_main=0)
    _use(monkeypatch, market)
    monkeypatch.setattr(bars, 'load', lambda: pd.DataFrame({'code': codes, 'date': '2026-01-05'}))
    monkeypatch.setattr(sources, 'sina_flow', lambda: _flow(market, [-2] * 20))
    frame, src = daily.take_snapshot(TODAY, saved=saved)
    result, src, _ = daily._best_snapshot(frame, src, saved, sources.SINA_SOURCE, daily.MIN_SNAPSHOT)
    assert src == sources.SINA_SOURCE and result.net_main.eq(0).all()
    assert '东财有效 19/21 只' in paths.LOG.read_text(encoding='utf-8')


@pytest.mark.parametrize('missing', [True, False])
def test_missing_or_nonfinite_flow_is_not_complete(env, monkeypatch, missing):
    market = _snap(net=(0, float('inf'), float('-inf')))
    _use(monkeypatch, market.drop(columns='net_main') if missing else market)
    monkeypatch.setattr(sources, 'snapshot_qq', lambda _: pytest.fail('行情已齐'))
    responses = iter([_flow(market, [None, -2, 0])])
    monkeypatch.setattr(sources, 'sina_flow', lambda: next(responses))
    frame, src = daily.take_snapshot(TODAY)
    assert src == sources.SINA_SOURCE and pd.isna(frame.net_main.iloc[0])
    assert frame.net_main.iloc[1:].tolist() == [-2, 0]


@pytest.mark.parametrize('partial, label, brief, node', [
    (False, sources.EM_SINA_SOURCE, '东财＋新浪', '新浪资金'),
    (True, sources.MIXED_SINA_SOURCE, '东财及腾讯＋新浪', '腾讯行情＋新浪资金'),
])
def test_saved_label_tracks_quote_and_flow_separately(env, monkeypatch, partial, label, brief, node):
    market = _snap(net=(0, None, None))
    _use(monkeypatch, market.iloc[:1] if partial else market)
    monkeypatch.setattr(sources, 'snapshot_qq', lambda _: market.assign(net_main=float('nan')))
    monkeypatch.setattr(sources, 'sina_flow', lambda: _flow(market, [1, 2, 3]))
    _pool_has(monkeypatch, TODAY, market)
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
    monkeypatch.setattr(daily, '_request_refresh', lambda: None)
    daily.close(now=_at(TODAY, 15, 40))
    row = daily.history_rows()[-1]
    assert row['snap'] == label and row['net_main'] is None
    assert f'>{brief}</td>' in web._hist_table([row])
    em, fallback = viz.pipeline({}, row, True)['nodes'][:2]
    assert em['state'] == 'warn' and fallback['label'] == node
    assert '腾讯' not in fallback['detail'] or partial
    assert label in (paths.REPORTS/'明日.html').read_text(encoding='utf-8')


@pytest.mark.parametrize('noon', [False, True])
@pytest.mark.parametrize('before, incoming, expected, values', [
    ('东财', (10, None, None), sources.EM_SINA_SOURCE, [1, 2, 3]),
    ('东财', (None, 20, 30), '东财', [10, 20, 30]),
    (sources.SINA_SOURCE, (10, None, None), sources.SINA_SOURCE, [11, 2, 3]),
])
def test_rerun_selects_one_best_complete_source(env, monkeypatch, noon, before, incoming, expected, values):
    d = paths.day_dir(TODAY)
    csv, label = (d/'midday.csv', d/'midday_source.txt') if noon else (d/'market.csv', d/'source.txt')
    old = _snap(net=(10 if before == '东财' else 11, None, None))
    if noon:
        old = old[['code', 'name', 'pct', 'amount', 'net_main']]
    daily._write_snapshot(old, csv, label, before)
    _use(monkeypatch, _snap(net=incoming))
    monkeypatch.setattr(sources, 'snapshot_qq', lambda _: _snap().assign(net_main=float('nan')))
    monkeypatch.setattr(sources, 'sina_flow', lambda: _flow(_snap(), [1, 2, 3]))
    if noon:
        daily.midday(clock=lambda: _at(TODAY, 11, 35))
    else:
        _pool_has(monkeypatch, TODAY, _snap())
        monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
        monkeypatch.setattr(daily, '_request_refresh', lambda: None)
        daily.close(now=_at(TODAY, 18))
    assert label.read_text(encoding='utf-8') == expected
    saved = daily._read_csv(csv)
    assert saved.set_index('code').loc[CODES, 'net_main'].tolist() == values
    if noon:
        assert saved.columns.tolist() == ['code', 'name', 'pct', 'amount', 'net_main']


@pytest.mark.parametrize('before, after', [('东财', sources.SINA_SOURCE), (sources.SINA_SOURCE, '东财')])
def test_more_quotes_cannot_replace_more_complete_saved_flow(env, monkeypatch, before, after):
    d = paths.day_dir(TODAY)
    old = _snap(net=(1, 0, -2))[['code', 'name', 'pct', 'amount', 'net_main']]
    daily._write_snapshot(old, d/'midday.csv', d/'midday_source.txt', before)
    snap = pd.concat([_snap(net=(None, None, 33)), _snap().iloc[:1].assign(code='sh600999')])
    monkeypatch.setattr(daily, 'take_snapshot', lambda *args: (snap, after))
    daily.midday(clock=lambda: _at(TODAY, 12))
    saved = daily._read_csv(d/'midday.csv')
    assert saved.code.tolist() == [*CODES, 'sh600999'] and saved.net_main.dropna().tolist() == [1, 0, -2]
    expected = '东财（腾讯补 1 只）' if before == '东财' else sources.MIXED_SINA_SOURCE
    assert (d/'midday_source.txt').read_text(encoding='utf-8') == expected


def test_missing_eastmoney_amount_is_not_a_tencent_quote(env, monkeypatch):
    d = paths.day_dir(TODAY)
    csv, label = d/'midday.csv', d/'midday_source.txt'
    daily._write_snapshot(_snap().iloc[:2], csv, label, '东财')
    _use(monkeypatch, _snap(net=(1, 0, None)))
    monkeypatch.setattr(sources, 'snapshot_qq', lambda _: pytest.fail('行情已齐'))
    daily.midday(clock=lambda: _at(TODAY, 11, 35))
    assert label.read_text(encoding='utf-8') == '东财'
    assert pd.isna(daily._read_csv(csv).set_index('code').at[CODES[-1], 'net_main'])


def test_noon_recovery_can_use_only_one_new_row_but_not_another_day(env, monkeypatch):
    d = paths.day_dir(TODAY)
    old = _snap().iloc[:2][['code', 'name', 'pct', 'amount', 'net_main']]
    daily._write_snapshot(old, d/'midday.csv', d/'midday_source.txt', '东财')
    _use(monkeypatch, _snap().iloc[-1:])
    monkeypatch.setattr(sources, 'snapshot_qq', lambda _: pd.DataFrame())
    daily.midday(clock=lambda: _at(TODAY, 12))
    assert daily._read_csv(d/'midday.csv').net_main.tolist() == [5e7, -1e7, 2e6]
    _use(monkeypatch, _snap(TODAY-timedelta(days=1)))
    with pytest.raises(daily.Skip):
        daily.midday(clock=lambda: _at(TODAY, 12))


def test_noon_no_usable_flow_does_not_write_empty_file(env, monkeypatch):
    _use(monkeypatch, _snap().assign(net_main=float('nan')))
    monkeypatch.setattr(sources, 'snapshot_qq', lambda _: pytest.fail('行情已齐'))
    with pytest.raises(daily.Skip, match='没有主力资金'):
        daily.midday(clock=lambda: _at(TODAY, 11, 35))
    assert not (paths.day_dir(TODAY)/'midday.csv').exists()


def test_force_never_saves_intraday_as_today_close(env, monkeypatch):
    _use(monkeypatch, _snap())
    monkeypatch.setattr(daily, '_catch_up', lambda *_: None)
    with pytest.raises(daily.Skip, match='还没收盘'):
        daily.close(force=True, now=_at(TODAY, 14, 59))
    assert not (paths.day_dir(TODAY)/'market.csv').exists()


def test_previous_day_reply_does_not_displace_todays_saved_close(env, monkeypatch):
    d = paths.day_dir(TODAY)
    daily._write_snapshot(_snap(net=(1, None, 3)), d/'market.csv', d/'source.txt', '东财')
    prior = TODAY - timedelta(days=3)
    _use(monkeypatch, _snap(prior))
    monkeypatch.setattr(sources, 'snapshot_qq', lambda _: _snap(prior).assign(net_main=float('nan')))
    _pool_has(monkeypatch, TODAY, _snap())
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
    monkeypatch.setattr(daily, '_request_refresh', lambda: None)
    assert daily.close(now=_at(TODAY, 18)) == TODAY
    assert daily._read_csv(d/'market.csv').net_main.dropna().tolist() == [1, 3]
    assert not (paths.day_dir(prior)/'market.csv').exists()


def test_close_repairs_invalid_saved_amounts_and_keeps_zero(env, monkeypatch):
    d = paths.day_dir(TODAY)
    daily._write_snapshot(_snap(net=(0, '-', 'inf')), d/'market.csv', d/'source.txt', '东财')
    _use(monkeypatch, _snap(net=(10, 20, 30)))
    _pool_has(monkeypatch, TODAY, _snap())
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
    monkeypatch.setattr(daily, '_request_refresh', lambda: None)
    daily.close(now=_at(TODAY, 18))
    assert daily._read_csv(d/'market.csv').net_main.tolist() == [0, 20, 30]


def test_more_complete_sina_can_replace_a_small_saved_batch(env, monkeypatch):
    d = paths.day_dir(TODAY)
    daily._update_info(_snap(), day=TODAY)
    old = _snap().iloc[:1][['code', 'name', 'pct', 'amount', 'net_main']]
    daily._write_snapshot(old, d/'midday.csv', d/'midday_source.txt', '东财')
    _use(monkeypatch, _snap().iloc[:1])
    monkeypatch.setattr(sources, 'snapshot_qq', lambda _: _snap().assign(net_main=float('nan')))
    monkeypatch.setattr(sources, 'sina_flow', lambda: _flow(_snap(), [10, 20, 30]))
    daily.midday(clock=lambda: _at(TODAY, 12))
    assert (d/'midday_source.txt').read_text(encoding='utf-8') == sources.MIXED_SINA_SOURCE
    assert daily._read_csv(d/'midday.csv').set_index('code').loc[CODES, 'net_main'].tolist() == [10, 20, 30]


@pytest.mark.parametrize('label', [None, '', daily.SOURCE_PENDING, '东财？', sources.QQ_SOURCE])
def test_missing_or_inconsistent_source_does_not_authorize_funds(env, label):
    day = date(2026, 12, 9)
    d = paths.day_dir(day)
    if label is not None:
        daily._write_text(label, d/'source.txt')
    daily._write_text('东财', d/'midday_source.txt')
    result = daily._flow_sources(d, _snap(day))
    assert result['close_source'] == '' and result['midday_source'] == '东财'
    daily._write_text('东财', d/'source.txt')
    (d/'midday_source.txt').unlink()
    assert daily._flow_sources(d, _snap(day))['midday_source'] == ''


def test_legacy_noon_before_sina_still_recognized(env):
    day = date(2026, 12, 4)
    assert daily._flow_sources(paths.day_dir(day), _snap(day)) == dict(close_source='东财', midday_source='东财')


@pytest.mark.parametrize('noon', [False, True])
def test_corrupt_snapshot_is_not_reused_and_can_be_replaced(env, noon):
    d = paths.day_dir(TODAY)
    path = d / ('midday.csv' if noon else 'market.csv')
    for bad in (_snap().assign(trade_date=TODAY - timedelta(days=1)), _snap().drop(columns='code'),
                pd.concat([_snap(), _snap().iloc[:1].assign(net_main=-1)])):
        daily._write_csv(bad, path)
        assert daily._saved_snapshot(d, midday=noon) == (None, '')
    path.write_bytes(b'code,net_main\n"broken')
    assert daily._saved_snapshot(d, midday=noon) == (None, '')
    daily._write_csv(_snap(), path)
    assert daily._saved_snapshot(d, midday=noon)[0].code.tolist() == CODES


def test_invalid_cached_pool_is_not_an_empty_pool(env):
    d = paths.day_dir(TODAY)
    for text in ('code\nsh600001\nsh600001\n', 'name\nA\n', 'code\n600001\n', 'code\n"broken', 'code\n'):
        daily._write_text(text, d/'zt.csv')
        assert daily._cached_pool(d, 'zt') is None
    (d/'zt.empty').touch()
    assert daily._cached_pool(d, 'zt').empty


def test_bad_archive_cannot_trigger_repairs_or_hide_valid_trade_evidence(env):
    d = paths.day_dir(TODAY)
    wrong_day = TODAY - timedelta(days=1)
    daily._write_csv(_snap(wrong_day).iloc[:1], d/'market.csv')
    daily._write_csv(_snap(wrong_day).iloc[1:2], d/'zt.csv')
    daily._write_text('code\n"broken', d/'zb.csv')
    daily._write_text(f'code\n{CODES[2]}\n', d/'dt.csv')
    assert daily._cached_pool(d, 'zt') is None
    assert daily._trade_evidence([TODAY]) == {CODES[2]: {str(TODAY)}}
    daily._write_csv(_snap().iloc[:1], d/'market.csv')
    assert daily._trade_evidence([TODAY]) == {CODES[0]: {str(TODAY)}, CODES[2]: {str(TODAY)}}


def test_conflicting_prices_are_not_selected_by_response_order(env, monkeypatch, qq):
    row = {**dict.fromkeys(sources.SNAP_FIELDS, 1), 'f12': '600001', 'f14': '甲', 'f297': TODAY.strftime('%Y%m%d')}
    other = dict(row, f12='600002')
    monkeypatch.setattr(sources, '_ulist', lambda part: [row, other, dict(row, f62=-1), other])
    assert sources.snapshot(['1.600001', '1.600002']).code.tolist() == ['sh600002']
    first = _quote(CODES[0], '150001')
    qq[0].append((200, first + _quote(CODES[1], '150001') + first.replace('~10~', '~11~', 1)))
    assert sources.snapshot_qq(CODES[:2]).code.tolist() == [CODES[1]]


def test_unknown_close_keeps_raw_values_out_of_totals_and_afternoon(env):
    day = date(2026, 12, 9)
    d = paths.day_dir(day)
    daily._write_text('东财', d/'midday_source.txt')
    market = _snap(day)
    midday = _snap(day, net=(1, 2, 3))
    daily._write_csv(market, d/'market.csv')
    original = (d/'market.csv').read_bytes()
    f = daily._features(bars.upsert(bars.load(), bars.from_snapshot(market, day)))
    result = recap.build(str(day), f, {}, market, midday, **daily._flow_sources(d, market))
    assert result['summary']['net_main'] is None and result['summary']['net_pm'] is None
    assert len(result['lists']['first']) == 1
    assert result['lists']['first'][['net_main', 'net_pm']].isna().all().all()
    assert (d/'market.csv').read_bytes() == original
