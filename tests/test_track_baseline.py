import pandas as pd
import pytest

from ashare import paths, regime, report, track, web


@pytest.fixture
def market(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path)
    info = pd.DataFrame({'code': ['sh600001', 'sz000001', 'sh600002', 'sz300001', 'sz000002'],
                         'name': ['甲', '乙', '*ST丙', '创业股', '丁']})
    days = pd.bdate_range('2026-01-05', periods=24).strftime('%Y-%m-%d').tolist()
    rows = []
    for code in info.code:
        for i, day in enumerate(days):
            # 甲日 1 收涨 2%，日 2 收涨 5%，日 3 平。乙日 1 收跌 2%，日 2 平，日 3 收涨 1%。
            close = ([100, 102, 105, 100] if code == 'sh600001' else [100, 98, 100, 101])[i] if i < 4 else 100
            rows.append(dict(code=code, date=day, n=30+i, volume=10, market_day=i, o=100., open=100.,
                             c=close, l=98., lu=110., locked=False, zt=False, one_word=False,
                             close_fill=float(close), close_wait=0))
    f = pd.DataFrame(rows).sort_values(['code', 'date']).reset_index(drop=True)
    # 丁第 1 天开盘封板。第 1 个信号日的快照显示乙当时仍为 ST。
    f.loc[(f.code == 'sz000002') & (f.market_day == 1), 'lu'] = 100
    (tmp_path / days[0]).mkdir()
    pd.DataFrame({'code': ['sz000001'], 'name': ['ST乙']}).to_csv(tmp_path/days[0]/'market.csv', index=False)
    return f, info, days


def picks(f, rows):
    p = pd.DataFrame(rows, columns=['date', 'code']).assign(list='first', net_am=0., net_pm=0.)
    return track.evaluate(p, f)


def test_daily_weights_and_same_day_uncertainty(market):
    f, info, days = market
    t = picks(f, [(days[0], 'sh600001'), (days[1], 'sh600001'), (days[1], 'sz000001')])
    summary = track.review_summary(t, f, info)
    r = summary.set_index('list').loc[track.BASELINE]
    # 两天分别 2 / 3 只。按规则日均 4.7%、(−0.3+0.7+0.7)/3%，各占一半。
    assert (r.days, r.n, r.blocked) == (2, 5, 1)
    assert (r.day1, r.d2, r.rule, r.win, r.stop) == (1.83, 2.53, 2.53, 83.33, 0.)
    own = summary.set_index('list').loc['first']
    # 名单首日 4.7%，次日两只均值 0.2%。两日配对差 0、−1/6 个百分点。
    assert (own.rule, own.paired, own.difference, own.margin) == (2.45, 2, -0.08, 0.17)
    assert '+2.53%' in '\n'.join(report._track(summary)) and '+2.53%' in web._track(summary, None)


def test_bad_name_archive_skips_only_the_affected_comparison_day(market):
    f, info, days = market
    t = picks(f, [(days[0], 'sh600001'), (days[1], 'sh600001')])
    path = paths.day_dir(days[0]) / 'market.csv'
    for text in ('bad,column\n1,2', 'code,name\n"broken', f'code,name,trade_date\nsz000001,甲,{days[1]}',
                 'code,name\nsz000001,甲\nsz000001,ST甲'):
        path.write_text(text, encoding='utf-8')
        summary = track.review_summary(t, f, info).set_index('list')
        assert summary.loc['first', 'paired'] == 1 and summary.loc[track.BASELINE, 'days'] == 1
        known = regime.known_names_ok(f)
        assert not known[f.date == days[0]].any() and known[f.date == days[1]].all()


def test_zero_flow_has_no_direction():
    assert track.flow_label(0, 0) == '上午平下午平'
    assert track.flow_label(0, -1) == '上午平下午出'
    assert track.flow_label(1, None) == ''


@pytest.mark.parametrize('pending_only', [False, True])
def test_no_results_show_dashes(market, pending_only):
    f, info, days = market
    t = picks(f, [(days[-1], 'sh600001')] if pending_only else [])
    summary = track.review_summary(t, f, info)
    assert f'| {track.BASELINE} |' + ' — |'*8 in '\n'.join(report._track(summary))
    assert f'{track.BASELINE}</td>' + '<td>—</td>'*8 in web._track(summary, None)
    assert '无法估计' in report.sample_note(summary)


def test_sample_note_after_twenty_days(market):
    f, info, days = market
    t = picks(f, [(day, 'sh600001') for day in days[:21]])
    summary = track.review_summary(t, f, info)
    for text in ['\n'.join(report._track(summary)), web._track(summary, None)]:
        assert '当前 21 个名单日' in text and '首板 21 天（' in text and '±' in text


@pytest.mark.parametrize(('difference', 'margin', 'expected'), [(-2., .5, '超过粗估误差'), (.3, .5, '在误差范围内'),
                                                               (None, None, '暂时无法判断')])
def test_sample_note_follows_the_reported_uncertainty(difference, margin, expected):
    summary = pd.DataFrame([dict(list='first', days=2, paired=1 if margin is None else 2, difference=difference, margin=margin)])
    for text in ('\n'.join(report._track(summary)), web._track(summary, None)):
        assert expected in text
