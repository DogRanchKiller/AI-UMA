from datetime import date, timedelta

import pandas as pd
import pytest

from ashare import bars, daily, paths, report, sources, themes, viz, web
from test_daily import TODAY, _at, _pool_has, _snap, _summary, _use, env
from test_sources import qq


QUOTES = [dict(code='sh000001', name='上证', close=3600.62, pct=-0.50),
          dict(code='sz399001', name='深证成指', close=10599.24, pct=-0.95),
          dict(code='sz399006', name='创业板指', close=2301.07, pct=-2.25)]


@pytest.mark.parametrize('problem', [None, 'date', 'missing', 'short', 'number', 'nan', 'zero_price'])
def test_index_quotes_single_complete_batch(qq, monkeypatch, problem):
    replies, batches, _ = qq
    logs = []
    monkeypatch.setattr(daily, 'log', logs.append)
    lines = []
    for i, q in enumerate(reversed(QUOTES)):
        fields = [''] * 88
        fields[1:5] = [q['name'], q['code'][2:], str(q['close']), '3618.69']
        fields[30:33] = ['20261207161427', '-18.07', str(q['pct'])]
        if i == 0:
            if problem == 'missing':
                continue
            if problem == 'short':
                fields = fields[:32]
            if problem == 'date':
                fields[30] = '20261204161427'
            if problem == 'number':
                fields[31] = '--'
            if problem == 'nan':
                fields[32] = 'NaN'
            if problem == 'zero_price':
                fields[3] = '0'
        lines.append(f'v_{q["code"]}="{"~".join(fields)}";')
    replies.append((200, '\n'.join(lines)))
    assert sources.index_quotes(date(2026, 12, 7)) == (None if problem else QUOTES)
    assert batches == [[q['code'] for q in QUOTES]]
    assert len(logs) == int(bool(problem))


def test_close_keeps_only_that_days_indices(env, monkeypatch):
    snap = _snap()
    _use(monkeypatch, snap)
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: snap.assign(net_main=float('nan'), industry=''))
    _pool_has(monkeypatch, TODAY, snap)
    monkeypatch.setattr(daily, '_catch_up', lambda *args, **kw: None)
    asked = []

    def quotes(day):
        asked.append(day)
        return QUOTES

    monkeypatch.setattr(sources, 'index_quotes', quotes)
    daily.close(now=_at(TODAY, 15, 40))
    assert asked == [TODAY] and _summary(TODAY)['indices'] == QUOTES

    # 休市时强制重做昨日：保留指数；旧摘要没有这一键时也不补。
    later = _at(TODAY + timedelta(days=1), 18)
    daily.close(force=True, now=later)
    assert asked == [TODAY] and _summary(TODAY)['indices'] == QUOTES

    # 用已存快照补发当天的报告也取指数，失败不耽误复盘。
    daily._write_text('待发布', paths.day_dir(TODAY) / 'published.txt')

    def unavailable(day):
        asked.append(day)
        raise OSError('本次请求失败')

    monkeypatch.setattr(sources, 'index_quotes', unavailable)
    daily.close(now=_at(TODAY, 18))
    assert asked == [TODAY, TODAY] and _summary(TODAY)['indices'] == QUOTES
    assert '本次请求失败' in paths.LOG.read_text(encoding='utf-8')

    daily._write_text('{}', paths.day_dir(TODAY) / 'summary.json')
    daily.close(force=True, now=later)
    assert asked == [TODAY, TODAY] and 'indices' not in _summary(TODAY)
    daily.close(force=True, now=_at(TODAY, 18))
    assert asked == [TODAY] * 3 and _summary(TODAY)['indices'] is None


CODES = [f'sh600{i:03}' for i in range(16)]
DAYS = ['2026-12-01', '2026-12-02', '2026-12-03', '2026-12-04', '2026-12-07']


def _theme_files(day, blocks, reason='题材'):
    stocks = pd.DataFrame({'code': CODES, 'name': CODES, 'reason': reason,
                           'first_seal': ['09:50', '09:45', '09:45', '09:40', *['10:00'] * 12]})
    rows = [(i, code, name, ' '.join(CODES[j] if j < len(CODES) else 'sh699999' for j in group))
            for i, (code, name, group) in enumerate(blocks, 1)]
    stock_path, block_path = themes._paths(day)
    daily._write_csv(stocks, stock_path)
    daily._write_csv(pd.DataFrame(rows, columns=['rank', 'block_code', 'block', 'main_codes']), block_path)


def test_theme_days_overlap_rank_cap_and_stocks(env):
    day = DAYS[-1]
    bars.save(bars.load().iloc[:0])
    # 同数按 rank；第九行的独立概念丢弃，仍然处理排在其后的合并项。
    blocks = [('01', '甲', [*range(7), 99]), ('02', '恰好八成', [0, 1, 2, 3, 7]),
              ('03', '不足八成', [0, 1, 7, 8])]
    blocks.extend((str(i), f'独立{i}', [i]) for i in range(9, 16))
    blocks.extend([('31', '同时满足两行', [0]), ('32', '交集为空', [99])])
    _theme_files(day, blocks)
    directory = paths.day_dir(day)
    boards = pd.DataFrame({'code': CODES[:7], 'boards': [1, 2, 2, 2, 4, None, 1]})
    daily._write_csv(boards, directory / 'picks.csv')
    daily._write_csv(boards.assign(boards=[1, 2, 2, 2, 3, None, 1]), directory / 'zt.csv')
    result = daily.theme_days(day)
    assert result['days'] == [day] and result['ok'] == [True]
    rows = result['rows']
    assert [r['block'] for r in rows] == ['甲', '不足八成', *[f'独立{i}' for i in range(9, 15)]]
    assert rows[0]['also'] == ['恰好八成', '同时满足两行'] and rows[0]['zt'] == [7]
    assert rows[0]['n'] == 7 and rows[0]['run'] == 1 and rows[0]['run_more']
    assert report.theme_run(rows[0]) == '今天在前 20'
    assert rows[0]['stocks'] == [dict(code=CODES[i], name=CODES[i], boards=b)
                                 for i, b in [(4, 3), (3, 2), (1, 2), (2, 2), (0, 1), (6, 1)]]
    (directory / 'zt.csv').unlink()
    assert daily.theme_days(day)['rows'][0]['stocks'][0]['boards'] == 4
    (directory / 'picks.csv').unlink()
    assert all(s['boards'] is None for s in daily.theme_days(day)['rows'][0]['stocks'])


@pytest.mark.parametrize('missing', ['no_file', 'blank_reason', 'no_blocks'])
def test_theme_days_missing_and_streaks(env, missing):
    bars.save(pd.concat([bars.load().iloc[:1].assign(date=day) for day in DAYS]))
    blocks = [('007', '改前名', [0]), ('', '无代码', [2])]
    _theme_files(DAYS[0], blocks)
    _theme_files(DAYS[1], [('01', '其他概念', [3])])
    if missing == 'blank_reason':
        _theme_files(DAYS[2], blocks, reason='  ')
    elif missing == 'no_blocks':
        _theme_files(DAYS[2], [])
    _theme_files(DAYS[3], [('007', '改前名', [99]), ('008', '无代码', [1])])
    _theme_files(DAYS[4], [('007', '改后名', [0]), ('', '无代码', [2]), ('10', '仅今日', [1])])
    result = daily.theme_days(DAYS[-1])
    assert result['days'] == DAYS and result['ok'] == [True, True, False, True, True]
    rename, no_code, new = result['rows']
    assert rename['zt'] == [1, None, None, 0, 1] and (rename['run'], rename['run_more']) == (2, True)
    assert no_code['zt'] == [1, None, None, 1, 1] and (no_code['run'], no_code['run_more']) == (2, True)
    assert new['zt'] == [None, None, None, None, 1] and (new['run'], new['run_more']) == (1, False)
    assert daily.theme_days(DAYS[2], n=2) == {'days': DAYS[1:3], 'ok': [True, False], 'rows': []}


T5 = {'days': DAYS[2:], 'ok': [True, False, True],
      'rows': [{'block': '人工智能', 'also': ['AIGC概念'], 'zt': [20, None, 13], 'run': 1, 'run_more': True, 'n': 7,
                'stocks': [dict(code='sh603232', name='格尔软件', boards=4), dict(code='sz000555', name='神州<信息>', boards=None)]}]}


def test_index_and_amount_lines():
    assert report.indices_text({}) == '指数 —' and report.indices_text({'indices': None}) == '指数没取到'
    assert report.indices_text({'indices': QUOTES}) == '上证 -0.50% · 深证成指 -0.95% · 创业板指 -2.25%'
    trend = [{'day': '2026-12-03', 'amount': 9423.87}, {'day': '2026-12-04', 'amount': 11452.06}]
    s = {'day': '2026-12-07', 'amount': 9285.21}
    assert report.amount_text(s, [*trend, s]) == '主板成交 9285 亿，比上一交易日少 18.9%'
    assert report.amount_text({**s, 'previous_day': '2026-12-03'}, trend) == '主板成交 9285 亿，比上一交易日少 1.5%'
    assert report.amount_text({**s, 'previous_day': '2026-12-02'}, trend) == '主板成交 9285 亿'
    assert report.amount_text({**s, 'amount': 11452.06}, trend) == '主板成交 11452 亿，和上一交易日持平'
    assert report.amount_text({**s, 'amount': None}, trend) == '主板成交 —'


def test_theme_and_industry_blocks_on_both_pages():
    md = '\n'.join(report._theme_section(T5))
    assert ('| 人工智能（并入 AIGC概念） | 20 | 没取到 | 13 | 今天在前 20，前一天的题材没取到 '
            '| 格尔软件 4板、神州<信息> 等 7 只 |') in md
    assert '12-04 的题材没取到。「—」= 那天没进前 20，不是 0 家。' in md
    html = web._theme5(T5)
    assert '<i class="miss" title="12-04 没取到"></i>' in html and 'title="12-07 13 家"><em>13</em></i>' in html
    assert '神州&lt;信息&gt;' in html and '格尔软件<small>4板</small>' in html and ' 等 7 只' in html
    assert '12-04 的题材没取到（虚线框）。' in html
    for ok, text in (([True, True, False], report.THEME_TODAY_MISSING), ([True, True, True], report.THEME_EMPTY)):
        t5 = {**T5, 'ok': ok, 'rows': []}
        assert f'<p class="empty">{text}</p>' in web._theme5(t5) and text in report._theme_section(t5)
    assert web._theme5(None) == '' and report._theme_section(None) == []
    ind5 = {'days': ['2026-12-07'], 'rows': [dict(industry='电力', zt=[3], first=2, ladder=1, zb=0, top=2, net=1.5, picks=2)]}
    assert web._ind5(ind5).startswith('<details class="ind5"><summary>行业近 1 日')


def test_ths_pool_day_is_flagged_on_history_page():
    row = {'day': '2026-12-07', 'snap': '东财', 'source_kind': 'ths', 'source': daily.THS_POOL_NOTE.format('涨停池'),
           'zt': 47, 'lists': {}}
    pool = next(n for n in viz.pipeline({}, row, True)['nodes'] if n['id'] == 'pool')
    assert pool['state'] == 'warn' and pool['detail'] == '2026-12-07 涨停池东财没取到，用的是同花顺的'
    assert '<span class="pill mid" title="涨停池东财没取到，用的是同花顺的">同花顺池子</span>' in web._hist_table([row])


def test_history_prioritizes_missing_pool_over_ths(env):
    daily._write_text('{"pool_missing":["dt"],"pool_source":{"zb":"同花顺"}}', paths.day_dir(TODAY) / 'summary.json')
    row, = daily.history_rows()
    assert row['source_kind'] == 'incomplete' and '没取到：跌停池' in row['source']
