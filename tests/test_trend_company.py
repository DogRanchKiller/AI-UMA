import gzip
import json
import os
from datetime import datetime

from ashare.trend_company import build


CODE = 'sz002467'
REPORT = dict(period='2026-09-30', published='2026-10-28', source='新浪', profit=100_000_000,
              core=-1_000_000, ocf=-50_000_000, yoy=10, ttm=1)


def _feed(root, day, at, report=REPORT, news=(), quotes=None):
    path = root / 'decision' / f'{day}.json'
    path.parent.mkdir(exist_ok=True)
    data = dict(day=day, updated=at, reports={CODE: report}, quotes=quotes or {},
                news={CODE: dict(source='巨潮', rows=news)})
    path.write_text(json.dumps(data), encoding='utf-8')


def _market(root, day, lines):
    folder = root / 'daily' / day
    folder.mkdir(parents=True)
    (folder / 'market.csv').write_text('code,trade_date,close,volume,industry\n' + lines, encoding='utf-8')


def test_cutoff_requires_both_acquisition_and_disclosure(tmp_path):
    _feed(tmp_path, '2026-12-11', '2026-12-13T14:56')
    _feed(tmp_path, '2026-12-14', '2026-12-14T10:00Z', dict(REPORT, profit=-20_000_000))
    _feed(tmp_path, '2026-12-15', '2026-12-15T16:00', dict(REPORT, published='2026-12-16', profit=8e8),
          [dict(day='2026-12-16', title='次日公告')])
    _feed(tmp_path, '2026-12-16', None, dict(REPORT, profit=9e8))
    assert not build(tmp_path, '2026-12-11', [CODE])[CODE]['evidence']
    old = build(tmp_path, '2026-12-14T17:59', [CODE])[CODE]
    assert '1.000 亿元' in old['summary'] and '2026-12-13 14:56' in old['evidence'][0]
    changed = build(tmp_path, '2026-12-14T18:00', [CODE])[CODE]
    assert '归母净利润非正' in changed['risks'][0] and '2026-12-14 18:00' in changed['evidence'][0]
    after = build(tmp_path, '2026-12-16', [CODE])[CODE]
    assert after['evidence'][0] == changed['evidence'][0] and not after['events']


def test_cross_day_duplicates_keep_first_seen_and_distinct_disclosures(tmp_path):
    item = dict(day='2026-12-11', title='股票交易异常波动公告', url='https://static.cninfo.com.cn/1.pdf')
    _feed(tmp_path, '2026-12-15', '2026-12-15T20:41', news=[item])
    _feed(tmp_path, '2026-12-17', '2026-12-17T20:46', news=[item, dict(item, title='同一原文的转载'),
          dict(item, title='股票交易异常波动 公告', url='https://data.eastmoney.com/1.html'),
          dict(item, day='2026-12-17', url='https://static.cninfo.com.cn/2.pdf')])
    row = build(tmp_path, '2026-12-17', [CODE])[CODE]
    assert [e['date'] for e in row['events']] == ['2026-12-17', '2026-12-11']
    assert '2026-12-15 20:41' in row['events'][1]['title'] and row['events'][1]['url'] == item['url']
    assert '2026-12-15 20:41' in row['evidence'][0]
    assert sum('异常波动' in text for text in row['risks']) == 1


def test_profit_progress_risks_and_same_source_peers(tmp_path):
    _feed(tmp_path, '2026-08-30', '2026-08-30T19:05', dict(REPORT, period='2026-06-30', published='2026-08-28', yoy=35))
    _feed(tmp_path, '2026-12-17', '2026-12-17T19:30', quotes={CODE: dict(pe=45), 'sh600000': dict(pe=10),
          'sh600001': dict(pe=-10), 'sh600002': dict(pe=40)})
    _market(tmp_path, '2026-12-17', f'{CODE},2026-12-17,30,500,软件\nsh600000,2026-12-17,12,800,软件\n'
            'sh600001,2026-12-17,2,100,软件\nsh600002,2026-12-17,8,200,通信\n')
    row = build(tmp_path, '2026-12-17', [CODE])[CODE]
    text = ''.join(row['evidence'])
    assert '+35.0% → 本期 +10.0%' in text and '新浪' in text
    assert '该范围内未见公告' in text and '当日公告清单未核' not in str(row['missing'])
    assert '腾讯市盈率 45.00 倍' in text and '中位数 10.00 倍（另 1 家）' in text
    assert '隐含市盈率 30.00 倍' in text and '26.40 元' in text
    assert '扣非后未盈利' in row['summary'] and '回款待核' in ''.join(row['risks'])
    assert '超预期程度未知' in ''.join(row['missing'])
    assert '情景演算' not in str(build(tmp_path, '2026-12-17T14:59', [CODE]))


def test_missing_corrupt_nonpositive_and_wrong_day(tmp_path):
    _feed(tmp_path, '2026-12-15', '2026-12-15T16:00', dict(REPORT, ttm=-1, profit=-1e8),
          [dict(day='2026-12-15', title='业绩预告', url='javascript:bad')])
    (tmp_path / 'decision/2026-12-16.json').write_text('{', encoding='utf-8')
    _market(tmp_path, '2026-12-16', f'{CODE},2026-12-16,30,20,软件\n')
    result = build(tmp_path, '2026-12-16', [CODE, 'sz000001'])
    assert result[CODE]['events'][0]['url'] == '' and '情景演算' not in str(result[CODE])
    assert '当日公告清单未核' in ''.join(result[CODE]['missing'])
    unknown = result['sz000001']
    assert set(unknown) == {'events', 'evidence', 'risks', 'summary', 'missing'}
    assert not unknown['events'] and not unknown['evidence'] and unknown['summary'] == '盈利待核'


def test_versioned_documents_and_bank_basis(tmp_path):
    _market(tmp_path, '2026-12-17', 'sh600036,2026-12-17,42.24,500,银行\n')
    early = build(tmp_path, '2026-12-12T17:00', ['sh600519'])['sh600519']
    assert '1225720858.PDF' not in str(early)
    result = build(tmp_path, '2026-12-17', ['sh600519', 'sh600036', 'sh600031'])
    events = result['sh600519']['events']
    assert any('1225720858.PDF' in e['url'] and '实施公告' in e['title'] for e in events)
    assert len({e['url'] for e in events}) == len(events)
    assert '隐含市净率' in str(result['sh600036']) and '隐含市盈率' not in str(result['sh600036'])
    assert '扣非归母同比 -' in str(result['sh600031']['risks'])


def test_restatable_snapshot_only_after_saved_and_uses_same_period(tmp_path):
    table = tmp_path / 'research/factor-study/quality/visible.csv.gz'
    table.parent.mkdir(parents=True)
    with gzip.open(table, 'wt', encoding='utf-8') as f:
        f.write('code,period,published,net_profit,roe,eps_ttm,gross_margin,net_margin,revenue,cfo_to_profit,debt_ratio\n')
        f.write(f'{CODE},2025-09-30,2025-10-22,100000000,,1,,,,,\n')
        f.write(f'{CODE},2025-12-31,2026-04-22,300000000,,3,,,,,\n')
        f.write(f'{CODE},2026-09-30,2026-10-22,150000000,,2,,,,,\n')
    at = datetime.fromisoformat('2026-12-14T00:38:39+08:00').timestamp()
    os.utime(table, (at, at))
    assert not build(tmp_path, '2026-12-13', [CODE])[CODE]['evidence']
    row = build(tmp_path, '2026-12-14', [CODE])[CODE]
    assert '+50.0%' in row['summary'] and '归母' not in row['summary']
    assert 'BaoStock' in row['evidence'][0] and '首版未核' in row['evidence'][0]
