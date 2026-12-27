import gzip
import json
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from ashare import sources
from ashare.lab.flow_events import run


DAYS = ['2026-12-07', '2026-12-08', '2026-12-09', '2026-12-10', '2026-12-11', '2026-12-14']
CODES = [f'sh60000{i}' for i in range(6)]


def _ctx(tmp_path):
    panel = pd.DataFrame([
        dict(date=d, code=c, close=10., is_limit=True, r1=1 if i < 3 else -1,
             y1=[4., 2., 1., 0., None, 20.][i], end1=DAYS[j+2] if j < 4 and i != 5 else None,
             y3=7., end3='2026-12-15')
        for j, d in enumerate(DAYS) for i, c in enumerate(CODES)])
    return dict(day=DAYS[-1], calendar=DAYS, data=tmp_path, panel=panel,
                bars=panel[['date', 'code']].assign(amount=1000.))


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding='utf8')


def _daily(tmp_path, d, net, source='东财', morning='东财'):
    folder = tmp_path / 'daily' / d
    _write(folder / 'summary.json', dict(day=d, flow_source=sources.FLOW_NAMES[source], zt=4))
    (folder / 'source.txt').write_text(source, encoding='utf8')
    (folder / 'midday_source.txt').write_text(morning, encoding='utf8')
    frame = pd.DataFrame(dict(code=CODES, trade_date=d, net_main=net, amount=1000, close=10, industry='银行'))
    frame.to_csv(folder / 'market.csv', index=False)
    frame.assign(net_main=[10, None, 5, 0, -1, 0], amount=500).to_csv(folder / 'midday.csv', index=False)
    frame.iloc[:4].assign(industry=['银行'] * 3 + ['电力']).to_csv(folder / 'zt.csv', index=False)
    return folder


def test_daily_pairs_exclude_unknown_and_weight_dates_equally(tmp_path):
    ctx = _ctx(tmp_path)
    original = ctx['panel'].copy()
    _daily(tmp_path, DAYS[0], [50, 0, None, None, 1001, None])
    _daily(tmp_path, DAYS[1], [0, 50, 50, 50, 50, 50])
    _daily(tmp_path, DAYS[-1], [50, 0, None, None, None, None])
    report = run(ctx)
    json.dumps(report, allow_nan=False)
    pd.testing.assert_frame_equal(ctx['panel'], original)
    strength = report['metrics']['signals']['东财·强度']
    assert (strength['days'], strength['known'], strength['hits']) == (3, 10, 7)
    # 首日差 4-2，次日差 (2+1+0)/3-4，按日均值 -0.5；末日未到期。
    assert strength['y1'] == dict(days=2, n=4, control=2, resolved=4, delta=-.5)
    assert strength['y3']['delta'] is None
    assert report['metrics']['current']['东财·强度']['y1']['n'] == 0


def test_sources_dates_and_missing_break_continuity(tmp_path):
    ctx = _ctx(tmp_path)
    for d in DAYS[:3]:
        _daily(tmp_path, d, [60, 0, 20, 90, 80, 20])
    _daily(tmp_path, DAYS[3], [60] * 6, source=sources.SINA_SOURCE)
    _daily(tmp_path, DAYS[4], [60] * 6)
    folder = _daily(tmp_path, DAYS[5], [60] * 6)
    (folder / 'source.txt').write_text('待确认', encoding='utf8')
    report = run(ctx)
    daily = report['daily']
    assert daily['东财·三日流入'][DAYS[2]]['hits'] == 5
    assert daily['东财·两段流入'][DAYS[0]]['known'] == 5
    assert daily['东财·两段流入'][DAYS[0]]['hits'] == 2
    assert daily['新浪·两段流入'][DAYS[3]]['known'] == 0
    assert report['metrics']['today']['source'] is None
    assert report['metrics']['signals']['东财·三日流入']['days'] == 1
    assert '新浪·三日流入' not in daily
    # 相邻存档不代表相邻交易日；日期错、摘要与标签冲突也不能补齐。
    folder = tmp_path / 'daily' / DAYS[1]
    (folder / 'market.csv').rename(folder / 'absent.csv')
    _write(tmp_path / 'daily' / DAYS[4] / 'summary.json', dict(day=DAYS[4], flow_source='新浪'))
    report = run(ctx)
    assert report['metrics']['signals']['东财·强度']['days'] == 2
    assert not report['metrics']['signals'].get('东财·三日流入', {}).get('known')


def test_industry_is_point_in_time_and_excludes_self(tmp_path):
    ctx = _ctx(tmp_path)
    _daily(tmp_path, DAYS[0], [0] * 6)
    folder = _daily(tmp_path, DAYS[1], [0] * 6)
    _write(folder / 'summary.json', dict(day=DAYS[1], source='下日重建', zt=4))
    market = pd.read_csv(folder / 'market.csv')
    market.loc[0, 'industry'] = None
    market.to_csv(folder / 'market.csv', index=False)
    market.assign(industry='最新分类').to_csv(tmp_path / 'info.csv', index=False)
    report = run(ctx)
    peers = report['daily']['同行六成上涨']
    assert peers[DAYS[0]]['hits'] == 3  # 只有下跌的三只各自有 3/5 同行上涨
    assert peers[DAYS[1]]['known'] == 0
    sealed = report['metrics']['signals']['封板同行另有≥2只']
    assert (sealed['days'], sealed['hits'], sealed['known']) == (1, 3, 4)


def test_unverified_noon_keeps_only_daily_strength(tmp_path):
    ctx = _ctx(tmp_path)
    folder = _daily(tmp_path, DAYS[0], [60] * 6)
    noon = folder / 'midday.csv'
    pd.read_csv(noon).drop(columns='trade_date').to_csv(noon, index=False)
    daily = run(ctx)['daily']
    assert daily['东财·两段流入'][DAYS[0]]['known'] == 0
    assert daily['东财·强度'][DAYS[0]]['hits'] == 6


def test_invalid_segment_amount_is_not_a_direction(tmp_path):
    ctx = _ctx(tmp_path)
    _daily(tmp_path, DAYS[-1], [511, 0, 505, 1001, -500, 0])
    current = run(ctx)['metrics']['current']
    assert current['东财·强度']['known'] == 5
    # 第一只午后净额 501 超过成交 500；第二只缺午间；第四只全天超额。
    assert current['东财·两段流入']['known'] == 3
    assert current['东财·两段流入']['hits'] == 1


def test_late_disclosure_and_unchecked_news_are_not_controls(tmp_path):
    ctx = _ctx(tmp_path)
    for d in (DAYS[0], DAYS[-1]):
        start = str(date.fromisoformat(d) - timedelta(days=6))
        news = {CODES[0]: dict(source='巨潮', rows=[dict(day=start, title='股东减持')]),
                CODES[1]: dict(source='巨潮', rows=[]),
                CODES[2]: dict(source='巨潮', rows=[dict(day='2026-12-15', title='风险提示')]),
                CODES[3]: dict(source='东财', rows=[]), CODES[4]: dict(source='巨潮', rows=None)}
        _write(tmp_path / 'decision' / f'{d}.json', dict(day=d, start=start, news=news,
               updated=d+'T17:30' if d == DAYS[0] else '2026-12-15T00:01'))
    report = run(ctx)
    event = report['metrics']['signals']['巨潮存档·风险词']
    assert (event['known'], event['hits'], event['y1']['delta']) == (2, 1, 2.)
    assert report['metrics']['today']['unverified_news']['巨潮'] == dict(known=2, hits=1, flags=1)
    assert report['metrics']['signals']['东财存档·有公告']['y1']['days'] == 0


def test_historical_batches_only_match_that_days_covered_codes(tmp_path):
    ctx = _ctx(tmp_path)
    root = tmp_path / 'research' / 'd1-3m-20261211'
    _write(root / 'news' / f'{DAYS[0]}-0.json', {
        CODES[0]: dict(source='巨潮', rows=[dict(day=DAYS[0], title='分红')]),
        CODES[1]: dict(source='巨潮', rows=[]), CODES[2]: dict(source='??', rows=[])})
    for i, c in enumerate(CODES):
        _write(root / 'sina' / f'{c}.json', [dict(opendate=d, trade=10, netamount=100 if i == 0 else 0,
               ratioamount=.1 if i != 1 else 0) for d in DAYS])
    signals = run(ctx)['metrics']['signals']
    assert signals['巨潮回补·有公告']['known'] == 2
    assert signals['新浪回补·强度']['known'] == 2
    assert signals['新浪回补·强度']['y1']['delta'] == 2.


def test_ftshare_rejects_wrong_time_and_bad_component_sum(tmp_path):
    ctx = _ctx(tmp_path)
    root = tmp_path / 'research' / 'flow_257' / 'ftshare'
    root.mkdir(parents=True)
    d = DAYS[0]
    for at in ('1130', '1530'):
        stamp = datetime.fromisoformat(d+'T15:30').replace(tzinfo=timezone(timedelta(hours=8)))
        data = dict(query=dict(date=d.replace('-', ''), time=at), ts_nanos=int(stamp.timestamp()) * 10**9,
                    rows={'600000.SH': [60, 30, 30], '600001.SH': [0, 10, -10], '600002.SH': [20, 10, 5]}, total=100)
        with gzip.open(root / f'{d}-{at}.json.gz', 'wt', encoding='utf8') as stream:
            json.dump(data, stream)
    signals = run(ctx)['metrics']['signals']
    assert signals['FT摘录·强度']['known'] == 2
    assert signals['FT摘录·两段流入']['known'] == 0


def test_empty_archive_is_unknown(tmp_path):
    ctx = _ctx(tmp_path)
    report = run(ctx)
    assert report['metrics']['current'] == {}
    assert '暂无' in report['summary']
    json.dumps(report, allow_nan=False)


def test_sina_followup_starts_after_first_verified_batch(tmp_path):
    ctx = _ctx(tmp_path)
    root = tmp_path / 'research' / 'd1-3m-20261211'
    for i, d in enumerate(DAYS[1:3]):
        _write(root / 'news' / f'{d}-0.json', {CODES[i]: dict(source='巨潮', rows=[])})
        _write(root / 'sina' / f'{CODES[i]}.json', [dict(opendate=day, trade=10, netamount=100 * i,
               ratioamount=.1 * i) for day in DAYS])
    report = run(ctx)
    track = report['daily']['新浪回补跟踪·强度']
    assert list(track) == DAYS[2:]
    assert track[DAYS[2]]['known'] == 1
    assert track[DAYS[3]]['y1']['delta'] == -2
    assert report['metrics']['coverage']['新浪回补跟踪']['known'] == 7
    assert report['metrics']['coverage']['新浪回补']['known'] == 2


def test_published_industry_snapshots_are_forward_only_and_expire(tmp_path):
    ctx = _ctx(tmp_path)
    root = tmp_path / 'research/model-lab/sources'
    for name in ('bao', 'csrc'):
        (root / name).mkdir(parents=True)
    groups = pd.DataFrame(dict(code=CODES, industry='66'))
    groups.to_csv(root / 'csrc/2025-12-08.csv', index=False)
    groups.to_csv(root / 'csrc/2026-12-10.csv', index=False)
    bao = groups.assign(code=[c[:2]+'.'+c[2:] for c in CODES], industry='J66货币金融服务',
                        industryClassification='证监会行业分类', updateDate=DAYS[2])
    bao.to_csv(root / 'bao/2026-12-07.csv', index=False)  # 更新日比查询日还晚
    bao.to_csv(root / 'bao/2026-12-09.csv', index=False)
    report = run(ctx)
    assert list(report['daily']['证监会季表·同行六成上涨']) == DAYS[:2] + DAYS[4:]
    assert list(report['daily']['BaoStock历史行业·同行六成上涨']) == DAYS[3:]
    assert report['metrics']['coverage']['证监会季表']['hits'] == 12


def test_periodic_reports_compare_actual_disclosures_only_with_earlier_reports(tmp_path):
    ctx = _ctx(tmp_path)
    root = tmp_path / 'research/model-lab/sources/cninfo'
    rows = [dict(seccode=c[2:], f001d_0102='2026-09-30', f002d_0102=DAYS[0], f006d_0102=actual)
            for c, actual in zip(CODES, [DAYS[0], DAYS[1], '', DAYS[-1], '2026-12-12', '2026-12-13'])]
    _write(root / '2026-09-30.json', dict(prbookinfos=rows, hasNextPage=False, totalRows=len(rows)))
    _write(root / '2025-12-31.json', dict(prbookinfos=rows, hasNextPage=False, totalRows=len(rows)))
    _write(root / '2026-06-30.json', dict(prbookinfos=rows, hasNextPage=True, totalRows=100))
    report = run(ctx)
    assert list(report['daily']) == ['巨潮回补·季报或半年报新披露']
    signal = report['daily']['巨潮回补·季报或半年报新披露']
    assert list(signal) == [DAYS[1], DAYS[2], DAYS[-1]]
    assert signal[DAYS[1]]['known'] == 1
    assert signal[DAYS[2]]['y1']['delta'] == -2
    assert (signal[DAYS[-1]]['known'], signal[DAYS[-1]]['hits']) == (4, 2)
    json.dumps(report, allow_nan=False)
