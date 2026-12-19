import json
from datetime import date, timedelta

import pytest

from ashare import paths, study_news


DAY = '2026-12-17'
CODE = 'sh600930'


@pytest.fixture
def save(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)

    def write(day, stamp, rows, folder='decision', source='巨潮', **extra):
        path = tmp_path / folder / f'{day}.json'
        path.parent.mkdir(exist_ok=True, parents=True)
        feed = dict(day=day, updated=stamp, start=str(date.fromisoformat(day) - timedelta(days=6)),
                    news={CODE: dict(source=source, rows=rows, **extra)})
        path.write_text(json.dumps(feed), encoding='utf-8')
    return write


def notice(title, number, day=DAY):
    return dict(day=day, title=title, url=f'https://static.cninfo.com.cn/finalpage/{day}/{number}.PDF')


def test_beijing_cutoff_and_missing_day(save):
    save(DAY, '2026-12-17T16:01Z', [notice('次日才补录', 1)])
    save(DAY, '2026-12-17T12:46Z', [notice('股票交易异常波动公告', 2), notice('未来', 3, '2026-12-18')],
         'dialogue/events')
    result = study_news.build(DAY)
    row, = result['rows']
    assert row['seen'] == '2026-12-17 20:46' and row['category'] == '风险待核'
    assert '异常条目 1 条' in ''.join(result['gaps'])
    assert '次日才补录' not in json.dumps(result, ensure_ascii=False, allow_nan=False)
    missing = study_news.build('2026-12-18')
    assert not missing['rows'] and '覆盖待核' in missing['summary']


def test_mirror_and_repeated_windows_preserve_first_seen_and_separate_issues(save):
    earlier = '2026-12-14'
    original = notice('债券发行（第二期）', 20, '2026-12-12')
    mirror = dict(original, title='债券发行 （第二期）', url='https://data.eastmoney.com/notices/detail/600930/AN20.html')
    save(earlier, earlier + 'T23:33', [mirror], source='东财')
    save(DAY, DAY + 'T20:46', [original, dict(original, url=original['url'] + '#page=2'), notice('债券发行（第三期）', 30)])
    save(DAY, DAY + 'T20:46', [original], 'dialogue/events')
    latest, old = study_news.build(DAY)['rows']
    assert latest['title'] == '债券发行（第三期）'
    assert old['url'] == original['url'] and old['seen'] == '2026-12-14 23:33'


def test_correction_keeps_original_without_rewriting_history(save):
    earlier = '2026-12-16'
    original = notice('关于重大合同的公告', 1, earlier)
    revised = notice('关于重大合同的公告（更正后）', 2)
    save(earlier, earlier + 'T20:00', [original])
    save(DAY, DAY + 'T21:00', [original, revised, notice('关于重大合同传闻的澄清公告', 3)])
    before, = study_news.build(earlier)['rows']
    assert before['category'] == '受益待核' and '回款' in before['detail']
    rows = {r['title']: r for r in study_news.build(DAY)['rows']}
    assert rows[revised['title']]['previous']['url'] == original['url']
    assert rows[original['title']]['category'] == '版本待核'
    assert rows['关于重大合同传闻的澄清公告']['category'] == '传闻待核'


def test_same_title_different_originals_and_untrusted_link(save):
    bad = dict(notice('终止合同公告', 3), url='https://static.cninfo.com.cn.example.org/3.pdf')
    save(DAY, DAY + 'T19:00', [notice('关于获得政府补助的公告', 1), notice('关于获得政府补助的公告', 2), bad])
    result = study_news.build(DAY)
    assert sum(r['category'] == '受益待核' for r in result['rows']) == 2
    risk, = [r for r in result['rows'] if r['category'] == '风险待核']
    assert 'url' not in risk and 'example.org' not in json.dumps(result)


def test_checked_empty_and_incomplete_are_distinct(save):
    save(DAY, DAY + 'T19:00', [], complete=False)
    assert '待核' in study_news.build(DAY)['summary']
    save(DAY, DAY + 'T19:00', [])
    assert '未见公告' in study_news.build(DAY)['summary']


def test_discard_wrong_stock_before_deduplication_and_risk_classification(save):
    save(DAY, DAY + 'T19:00:45', [dict(notice('诉讼公告', 1), code='sh600111'),
                                 dict(notice('董事会决议', 1), code=CODE)])
    result = study_news.build(DAY)
    row, = result['rows']
    assert row['title'] == '董事会决议' and row['seen'] == DAY + ' 19:00'
    assert '异常条目 1 条' in ''.join(result['gaps'])
    assert '诉讼' not in json.dumps(result, ensure_ascii=False)


def test_order_chain_across_windows_and_no_counting_framework_twice(save):
    start = '2026-11-06'
    framework = notice('关于签订海港项目框架协议的公告', 11, start)
    contract = notice('关于子公司签署海港项目供货合同的公告', 12, '2026-12-13')
    change = notice('关于海港项目合同降价的公告', 13, '2026-12-15')
    clarification = notice('关于海港项目的澄清公告', 14)
    other = notice('关于南山项目供货合同的公告', 15)
    save(start, start + 'T20:30', [framework])
    save('2026-12-13', '2026-12-13T20:35', [contract])
    save(DAY, DAY + 'T19:00', [change, contract, clarification, contract, other])
    result = study_news.build(DAY)
    assert result['documents'] == 4 and result['possibleDuplicates'] == 1
    rows = {r['url']: r for r in result['rows']}
    assert len(rows) == 5 and 'chain' not in rows[other['url']]
    latest = rows[clarification['url']]
    assert latest['chain'] == [r['url'] for r in (framework, contract, change, clarification)]
    assert '框架意向 → 2026-12-13 合同 → 2026-12-15 条款变更 → 2026-12-17 澄清' in latest['detail']
    assert '不累加' in latest['detail'] and '历史关联' in rows[framework['url']]['title']
    assert '降价' not in json.dumps(study_news.build('2026-12-13')['rows'], ensure_ascii=False)


def test_ambiguous_and_distinct_order_numbers_are_not_merged(save):
    save(DAY, DAY + 'T19:00', [notice('关于子公司签订重大合同', 1), notice('关于合同变更', 2),
                              notice('关于合同编号：K1的签署公告', 3), notice('关于合同号K2的降价公告', 4),
                              notice('关于募投项目延期的公告', 5)])
    rows = study_news.build(DAY)['rows']
    assert len(rows) == 5 and not any('chain' in r for r in rows)
    assert sum('不能认定同一订单' in r['detail'] for r in rows) == 2
    assert 'stage' not in next(r for r in rows if '募投' in r['title'])


def test_second_revision_shows_earlier_title_with_link_and_visibility(save):
    initial = notice('关于问询函回复', 9, '2026-11-20')
    old = notice('关于问询函回复（修订稿）', 1, '2026-12-01')
    new = notice('关于问询函回复（第二次修订稿）', 2)
    save('2026-11-20', '2026-11-20T21:00', [initial])
    save('2026-12-01', '2026-12-02T23:00', [old])
    save(DAY, DAY + 'T20:00', [new])
    revised, original, first = study_news.build(DAY)['rows']
    assert first['previous']['url'] == original['url'] == initial['url']
    assert revised['previous']['url'] == first['url'] == old['url']
    assert old['title'] in revised['detail'] and '正文差异待核' in revised['detail']
    assert new['title'] in first['detail'] and '2026-12-02 23:00' in first['detail']
