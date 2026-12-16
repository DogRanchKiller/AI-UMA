import json

import pandas as pd
import pytest

from ashare import paths, relay, report, web

B, P, D, E = '2026-12-04', '2026-12-07', '2026-12-08', '2026-12-09'
CAL = [B, P, D, E]


@pytest.fixture
def days(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')

    def put(day, name, rows):
        d = paths.day_dir(day)
        d.mkdir(parents=True, exist_ok=True)
        if name == 'summary':
            (d / 'summary.json').write_text(json.dumps(rows, ensure_ascii=False), encoding='utf-8')
            return
        frame = pd.DataFrame(rows, columns=['code', 'name', 'pct'] if not rows else None)
        frame.to_csv(d / f'{name}.csv', index=False)
        if not rows:
            (d / f'{name}.empty').write_text('已核实', encoding='utf-8')   # 和 daily._pools 一样：真空池有凭据
    return put


def _zt(*rows):
    return [dict(code=c, name=n, boards=b, pct=10.0, first_seal='09:30') for c, n, b in rows]


def _market(*rows):
    # 昨收都是 10，最高价按收盘涨幅算（涨 10% 的就是碰到涨停价 11）
    return [dict(code=c, name=n, pct=p, preclose=10.0, open=10.0, high=round(10 * (1 + max(p, 0) / 100), 2))
            for c, n, p in rows]


def test_touched_counts_break_then_limit_down_once_and_skips_st_and_halted(days):
    days(E, 'summary', {'day': E})
    days(D, 'zt', _zt(('sh600001', '甲', 2), ('sh600002', '乙', 1), ('sh600003', '丙', 1), ('sh600004', '丁', 1),
                     ('sh600005', '戊', 1), ('sh600006', '己', 1)))
    days(D, 'market', _market(('sh600006', '*ST己', 10.0)))      # 昨天已经是 ST 的不进昨天的档
    days(E, 'zt', _zt(('sh600001', '甲', 3)))
    # 乙炸板后又跌停：去向表记「跌停」，接力仍算摸到过一次；丙今天戴帽；丁停牌
    days(E, 'zb', [dict(code='sh600002', name='乙', pct=-10.0)])
    days(E, 'market', _market(('sh600001', '甲', 10.0), ('sh600002', '乙', -10.0), ('sh600003', '*ST丙', 1.0),
                              ('sh600005', '戊', 2.0)))
    first, second, _ = relay.day_counts(E, CAL)
    assert first == dict(tier='首板', n=2, halted=1, sealed=0, touched=1)
    assert second == dict(tier='2 板', n=1, halted=0, sealed=1, touched=1)


def test_unverified_or_rebuilt_pools_are_not_zero(days):
    days(E, 'summary', {'day': E})
    days(D, 'zt', _zt(('sh600001', '甲', 1)))
    assert relay.day_counts(E, CAL) is None                       # 今天涨停池没取到
    days(E, 'zt', _zt(('sh600009', '己', 1)))
    pd.DataFrame(columns=['code', 'name']).to_csv(paths.day_dir(E) / 'zb.csv', index=False)
    [first, *_] = relay.day_counts(E, CAL)
    assert first['touched'] is None and first['sealed'] == 0       # 炸板池空文件没有凭据：摸到写「—」，封住照算
    assert first['halted'] is None                                 # 没有快照和日线证据：不知道谁停牌
    days(E, 'zb', [])                                              # 炸板池核实为空，但没有收盘快照：最高价核不了
    assert relay.day_counts(E, CAL)[0]['touched'] is None
    (paths.day_dir(D) / 'zt_rebuilt').write_text('重建', encoding='utf-8')
    assert relay.day_counts(E, CAL) is None                       # 按日线重建的池子不用


def test_previous_day_conflict_is_not_paired(days):
    days(E, 'summary', {'day': E, 'previous_day': P})             # 摘要说上一天是 12-07，日历说 12-08
    days(D, 'zt', _zt(('sh600001', '甲', 1)))
    days(E, 'zt', _zt(('sh600001', '甲', 2)))
    assert relay.day_counts(E, CAL) is None
    assert relay.day_counts(E) is None                            # 没有日历时按摘要配 12-07，那天没有池子


def test_corrupt_quotes_do_not_prove_a_touch_or_override_a_missing_pool(days):
    row = dict(code='sh600001', name='甲', trade_date=E, preclose=10, open=10, low=9, high=11, close=10)
    days(D, 'zt', _zt(('sh600001', '甲', 1)))
    today = _zt(('sh600002', '乙', 1))
    days(E, 'zt', today)
    days(E, 'zb', [])
    for rows in ([dict(row, trade_date=D)], [row, dict(row, high=10)], [dict(row, close=12)]):
        days(E, 'market', rows)
        assert relay.day_counts(E, CAL, {E: {'sh600001'}})[0]['touched'] is None
    days(E, 'market', [row])
    assert relay.day_counts(E, CAL)[0]['touched'] == 1
    days(E, 'zt', today + today)
    assert relay.day_counts(E, CAL) is None


def test_window_uses_last_five_calendar_days_not_older_summaries(days):
    cal = ['2026-12-01', '2026-12-02', '2026-12-03', B, P, D, E]
    for day in cal:
        days(day, 'zt', _zt(('sh600001', '甲', 1)))
        days(day, 'zb', [])
        days(day, 'market', _market(('sh600001', '甲', 10.0)))
    days(E, 'summary', {'day': E})
    # 12-03 的涨停池没了：12-03、12-04 两天都配不上，只算 3 天，不往前借 12-01、12-02 凑满 5 天
    (paths.day_dir('2026-12-03') / 'zt.csv').unlink()
    rel = relay.build(E, cal, traded={})
    assert rel['days'] == 3 and rel['first'] == P and rel['window'][0]['n'] == 3


def test_window_sums_shares_and_reports_days_counted(days):
    days(E, 'summary', {'day': E})
    days(P, 'zt', _zt(('sh600001', '甲', 1), ('sh600002', '乙', 1)))
    days(D, 'zt', _zt(('sh600001', '甲', 2), ('sh600003', '丙', 1), ('sh600004', '丁', 1), ('sh600005', '戊', 1)))
    days(D, 'zb', [])
    days(E, 'zt', _zt(('sh600003', '丙', 2)))
    days(E, 'zb', [dict(code='sh600004', name='丁', pct=3.0)])
    days(D, 'market', _market(('sh600001', '甲', 10.0), ('sh600002', '乙', 1.0)))
    days(E, 'market', _market(('sh600003', '丙', 10.0), ('sh600004', '丁', 3.0), ('sh600005', '戊', -1.0)))
    traded = {D: {'sh600001', 'sh600002'}, E: {'sh600003', 'sh600004', 'sh600005'}}
    rel = relay.build(E, CAL, traded)
    assert rel['days'] == 2 and rel['window'][0] == dict(tier='首板', n=5, sealed=2, touch_n=3, touch_sealed=2, touch_days=2)
    md = report.relay_section(rel)
    assert '| 首板 | 3 | 2 | 1 | 1/3（33%） | 1/2（50%） | 2/5（40%） | 2/3（67%） |' in md
    assert '只有 2 天' in md and '不是成功率预测' in md


def test_touch_coverage_note_reports_five_four_five_days_by_tier(days):
    cal = ['2026-12-02', '2026-12-03', *CAL]
    traded = {}
    prior = []
    for i, day in enumerate(cal):
        current = [(f'sh6000{i}{level}', name, level) for level, name in ((1, '甲'), (2, '乙'), (3, '丙'))]
        days(day, 'zt', _zt(*current))
        days(day, 'zb', [])
        # 昨晚各档都有交易。仅有一天，昨二板缺当日快照，无法核实最高价。
        traded[day] = {code for code, _, _ in prior}
        days(day, 'market', _market(*[(code, name, 2.) for code, name, level in prior + current
                                     if not (day == D and level == 2 and (code, name, level) in prior)]))
        prior = current

    rel = relay.build(E, cal, traded)
    assert [tier['touch_days'] for tier in rel['window']] == [5, 4, 5]
    note = '「近 5 日 封住 / 摸到」各档实际可核天数为首板 5 天、2 板 4 天、3 板及以上 5 天。'
    assert note in report.relay_section(rel)
    assert note in web.relay_section(rel)

    # 补齐昨二板缺的当日快照后，三档都可核五天，两个版本都只显示短句。
    market = pd.read_csv(paths.day_dir(D) / 'market.csv', dtype={'code': str})
    missing = _market(('sh600032', '乙', 2.))
    days(D, 'market', market.to_dict('records') + missing)
    rel = relay.build(E, cal, traded)
    assert [tier['touch_days'] for tier in rel['window']] == [5, 5, 5]
    for text in (report.relay_section(rel), web.relay_section(rel)):
        assert '各档实际可核天数均为 5 天。' in text and '各档实际可核天数为首板' not in text


def test_broken_top_lists_day_before_yesterday_leaders_that_broke(days):
    days(E, 'summary', {'day': E, 'ladder': {'5': 1, '2': 3}, 'pool_source': {'zt': '东财'}})
    days(P, 'zt', _zt(('sh600001', '甲', 4), ('sh600002', '乙', 4), ('sh600003', '丙', 2)))
    days(D, 'zt', _zt(('sh600001', '甲', 5)))
    days(D, 'market', _market(('sh600001', '甲', 10.0), ('sh600002', '乙', 2.75)))
    days(E, 'auction', [dict(code='sh600002', name='乙', pct=-6.46)])
    days(E, 'market', _market(('sh600002', '乙', -10.02)))
    days(E, 'zt', _zt(('sh600001', '甲', 6)))
    rel = relay.build(E, CAL)
    assert rel['gaps'] == dict(top=5, empty=[4, 3])
    [row] = rel['broken']['rows']
    assert row['code'] == 'sh600002' and not row['sealed']
    md = report.relay_section(rel)
    assert '最高 5 板，下面 4 板、3 板空着' in md and '| 乙 | 600002 | +2.75% | -6.46% | -10.02% | 没有 |' in md
    html = web.relay_section(rel)
    assert html.startswith('<section id="relay">') and '<span class="down">-10.02%</span>' in html


def test_all_leaders_continued_keeps_section(days):
    # 12-10 会遇到的情况：前天唯一最高板昨天继续封住，断板名单是空表，整段不能因此消失
    days(E, 'summary', {'day': E, 'ladder': {'6': 1}, 'pool_source': {'zt': '东财'}})
    days(P, 'zt', _zt(('sh600001', '甲', 4), ('sh600002', '乙', 1)))
    days(D, 'zt', _zt(('sh600001', '甲', 5)))
    days(D, 'zb', [])
    days(D, 'market', _market(('sh600001', '甲', 10.0), ('sh600002', '乙', 1.0)))
    days(E, 'zt', _zt(('sh600001', '甲', 6)))
    days(E, 'zb', [])
    days(E, 'market', _market(('sh600001', '甲', 10.0)))
    rel = relay.build(E, CAL)
    assert rel['broken']['rows'] == [] and rel['broken']['continued'] == rel['broken']['n'] == 1
    md = report.relay_section(rel)
    assert '最高 4 板的 1 只，昨天（12-08）都继续封住了' in md and '| 3 板及以上 | 1 | 1 | 1 |' in md
    assert 'id="relay"' in web.relay_section(rel)


def test_broken_top_ignores_st_and_separates_halted(days):
    days(E, 'summary', {'day': E})
    days(P, 'zt', _zt(('sh600001', '*ST甲', 8), ('sh600002', '乙', 4), ('sh600003', '丙', 4)))
    days(D, 'zt', _zt(('sh600009', '己', 1)))
    days(D, 'market', _market(('sh600003', '丙', -3.0)))            # 乙昨天没有任何成交证据
    days(E, 'zt', _zt(('sh600009', '己', 2)))
    b = relay.build(E, CAL)['broken']
    assert b['top'] == 4 and [r['code'] for r in b['rows']] == ['sh600003'] and b['unknown'] == ['乙']
    assert '另有 1 只昨天停牌或缺行情，不算断板：乙' in report.relay_section(relay.build(E, CAL))


def test_evening_facts_reseal_open_at_limit_and_yesterday_sealed_vs_broken(days):
    days(E, 'summary', {'day': E})
    days(D, 'zt', _zt(('sh600001', '甲', 1), ('sh600002', '乙', 1)))
    days(D, 'zb', [dict(code='sh600003', name='丙', pct=4.0), dict(code='sh600004', name='丁', pct=3.0)])
    # 甲开在涨停价封住、炸过一次；乙收盘没封住但最高碰到涨停价、东财没算进炸板池；戊开在涨停价、收盘打开在炸板池
    days(E, 'zt', [dict(code='sh600001', name='甲', boards=2, pct=10.0, first_seal='09:25', breaks=1),
                   dict(code='sh600009', name='己', boards=1, pct=10.0, first_seal='10:00', breaks=0)])
    days(E, 'zb', [dict(code='sh600005', name='戊', pct=5.0)])
    days(E, 'market', [dict(code=c, name=n, open=o, high=h, close=cl, preclose=10.0, pct=p) for c, n, o, h, cl, p in (
        ('sh600001', '甲', 11.0, 11.0, 11.0, 10.0), ('sh600002', '乙', 10.2, 11.0, 10.4, 4.0),
        ('sh600003', '丙', 10.0, 10.3, 10.2, 2.0), ('sh600004', '丁', 10.0, 10.0, 9.6, -4.0),
        ('sh600005', '戊', 11.0, 11.0, 10.5, 5.0), ('sh600009', '己', 10.0, 11.0, 11.0, 10.0))])
    rel = relay.build(E, CAL)
    assert rel['today'][0] == dict(tier='首板', n=2, halted=0, sealed=1, touched=2)   # 乙按最高价算摸到过
    assert rel['resealed'] == dict(n=2, sealed=1) and rel['opened'] == dict(n=2, sealed=1, broke=1)
    v = rel['versus']
    assert (v['sealed']['traded'], v['sealed']['up'], v['broken']['traded'], v['broken']['mean']) == (2, 2, 2, -1.0)
    md = report.relay_section(rel)
    assert '今天炸开过的 2 只，收盘又封住 1 只（50%）' in md and '今天开盘就在涨停价的 2 只，收盘封住 1 只' in md
    assert '昨天炸开没封住的 2 只今天平均 -1.00%，1 只收涨' in md
    # 收盘快照里少了乙（日线证明它有成交）：乙到底碰没碰到涨停价核不了，首板「摸到」写「—」（Onyx 12-10）
    market = pd.read_csv(paths.day_dir(E) / 'market.csv', dtype={'code': str})
    market[market.code != 'sh600002'].to_csv(paths.day_dir(E) / 'market.csv', index=False)
    first = relay.day_counts(E, CAL, traded={E: {'sh600001', 'sh600002'}})[0]
    assert first['n'] == 2 and first['sealed'] == 1 and first['touched'] is None


def test_insert_puts_section_after_fate_and_only_into_one_slot():
    text = '# 标题\n\n## 连板梯队\n\n表\n\n## 昨天涨停的今天去哪了\n\n去向\n\n## 题材近五日\n\n题材\n'
    out = relay.insert_md(text, relay.MD_TITLE + '\n\n接力表\n')
    assert out.index('去向') < out.index('接力表') < out.index('## 题材近五日')
    assert relay.insert_md(text, '') == text
    assert relay.insert_md('# 标题\n\n## 说明\n', '## 接力\n').index('## 接力') < 9
    assert relay.insert_html('a' + relay.SLOT + 'b', '<x>') == 'a<x>b'
    assert relay.insert_html('a' + relay.SLOT * 2, '<x>') == 'a' + relay.SLOT * 2
