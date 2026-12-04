"""离线协议回归：模拟 HTTP 边界，不读缓存、系统行情或真凭证。"""
from datetime import date, datetime
import json
import time

import pytest
import requests

from ashare import flow_feed as ff


DAY = date(2024, 11, 29)
AS_OF = DAY.isoformat()
URL = 'https://finance.eastmoney.com/a/202411291234567890.html'
URL2 = 'https://finance.eastmoney.com/a/202411291234567891.html'
PUB = '2024年11月29日 16:59'
DATE_TEXT = '沪指11月29日上涨1.89%，申万所属行业中'
HEADER = '<tr><th>代码</th><th>简称</th><th>今日涨跌幅（%）</th><th>主力资金流量（万元）</th><th>今日换手率（%）</th></tr>'
POS = '<tr><td>302132</td><td><a data-code="116,98765">测试甲</a></td><td>1.30</td><td>+1,234.56</td><td>2.31</td></tr>'
NEG = '<tr><td>000823</td><td>测试乙</td><td>-0.15</td><td>-36114.78</td><td>0.54</td></tr>'
CLOSE = int(datetime(2024, 11, 29, 15, 5, tzinfo=ff._SH).timestamp())


def article(url=URL, sector='电子', combined=False):
    table = lambda *rs: '<table><tbody>' + HEADER + ''.join(rs) + '</tbody></table>'
    if combined:
        tables = f'<p>{sector}行业资金流向排名</p>' + table(NEG, POS)
    else:
        tables = f'<p>{sector}行业资金流入榜</p>' + table(POS) + f'<p>{sector}行业资金流出榜</p>' + table(NEG)
    return f'''<html><head><meta name="mobile-agent" content="format=html5; url={url.replace('finance.', 'wap.')}"></head>
    <body><div id="topbox"><div class="title">日报</div><div class="infos"><div class=" item">{PUB}</div>
    <div class="item">来源： <b>证券时报网</b></div></div></div><div id="ContentBody"><p>{DATE_TEXT}，电子行业上涨。</p>
    <p>资金面上看，两市主力资金全天净流入1.23亿元。</p><p>{sector}行业今日上涨2.01%，全天主力资金净流出53.12万元，该行业所属的个股共2只。</p>
    <p>统计来自当日个股。（数据宝）</p>{tables}<p>（文章来源：证券时报网）</p></div>
    <aside>推荐日期 {PUB}。{DATE_TEXT}；来源：证券时报网。{sector}行业资金流入榜{table(POS)}</aside></body></html>'''


def mock_articles(monkeypatch, mapping):
    monkeypatch.setattr(ff, '_read', lambda url, params, deadline: mapping[url].encode())


@pytest.mark.parametrize('combined', [False, True])
def test_article_signs_units_table_code_source_date_not_recommendations(monkeypatch, combined):
    mock_articles(monkeypatch, {URL: article(combined=combined)})
    snapshot = ff.fetch_articles(AS_OF, [URL])
    assert snapshot['as_of'] == AS_OF and snapshot['coverage'] == 'partial'
    assert '非沪深全市场' in snapshot['coverage_note'] and snapshot['source_url'] == URL
    assert snapshot['sector_totals'] == {'电子': -531200}  # 正文万元，不把榜内正负求和当行业总额
    rows = {r['code']: r for r in snapshot['rows']}
    assert set(rows) == {'302132', '000823'} and len(snapshot['rows']) == 2
    assert rows['302132'] == dict(code='302132', name='测试甲', sector='电子', exchange='SZ',
                                 net_yuan=12345600, pct_change=1.3, trade_date=AS_OF, source_url=URL)
    assert rows['000823']['net_yuan'] == -361147800 and rows['000823']['pct_change'] == -0.15
    proof = snapshot['evidence']
    assert proof['trade_date'] == AS_OF and proof['close_verified'] is True and proof['timezone'] == 'Asia/Shanghai'
    assert [(p['url'], p['sector'], p['row_count'], p['published_at'], p['trade_date']) for p in proof['articles']] == [
        (URL, '电子', 2, '2024-11-29T16:59:00+08:00', AS_OF)]


@pytest.mark.parametrize(('gap', 'can_parse'), [
    ('<p>　　</p>', True),                 # 2026-11-20 电子流出榜实际排版
    ('\n<p>&nbsp;</p>\n<p> \t</p>', True),
    ('<p>　　</p>午盘榜', False),
    ('午盘统计<p>　　</p>', False),
    ('<p>注：以下是成交额</p><p>　　</p>', False),
    ('<p><img alt="另一份表"></p>', False),
    ('<p data-kind="其他统计">　　</p>', False),
    ('<div>　　</div>', False),
    ('<!-- 另一张表 -->', False),
])
def test_caption_accepts_only_plain_blank_paragraphs(monkeypatch, gap, can_parse):
    caption = '<p>电子行业资金流出榜</p>'
    mock_articles(monkeypatch, {URL: article().replace(caption, caption + gap)})
    if not can_parse:
        with pytest.raises(ff.FlowFeedError, match='表与行业标题不一致'):
            ff.fetch_articles(AS_OF, [URL])
        return
    snap = ff.fetch_articles(AS_OF, [URL])
    assert snap['evidence']['articles'][0]['rank_tables'] == ['流入榜', '流出榜']
    assert [(r['code'], r['net_yuan']) for r in snap['rows']] == [('302132', 12345600), ('000823', -361147800)]


@pytest.mark.parametrize(('before', 'after', 'reason'), [
    ('2024年11月29日 16:59', '2023年11月29日 16:59', '非目标日'),
    ('2024年11月29日 16:59', '2024年11月29日 14:59', '非目标日'),
    ('2024年11月29日 16:59', '今日发布', '发布时间'),
    (DATE_TEXT, DATE_TEXT.replace('29日', '28日'), '正文交易日'),
    (DATE_TEXT, DATE_TEXT.replace('11月', '2023年11月'), '正文交易日'),
    ('申万所属行业', '热门概念', '沪深申万行业'),
    ('两市主力资金全天净', '两市主力资金午盘净', '全天'),
    ('来源： <b>证券时报网', '来源： <b>网络用户', '来源'),
    ('（数据宝）', '（研究者）', '署名'),
    ('（文章来源：证券时报网）', '（文章来源：其他）', '署名'),
    ('主力资金流量（万元）', '主力资金流量（亿元）', '表头'),
    ('今日换手率（%）', '今日换手额（万元）', '表头'),
    ('今日换手率（%）', '换手率', '表头'),
    ('<td>2.31</td>', '<td>NaN</td>', '今日换手率'),
    ('今日涨跌幅（%）', '今日换手率（%）', '表头'),
    ('电子行业资金流出榜', '计算机行业资金流出榜', '标题不一致'),
    ('电子行业资金流出榜', '电子行业资金流入榜', '重复'),
    ('电子行业今日上涨2.01%', '钙钛矿行业今日上涨2.01%', '申万一级'),
    ('+1,234.56', '-', '非有效数值'),
    ('+1,234.56', 'NaN', '非有效数值'),
    ('+1,234.56', '12,34.00', '非有效数值'),
    ('+1,234.56', '-123', '符号'),
    ('-36114.78', '36114.78', '符号'),
    ('<td>302132', '<td>399001', '沪深 A 股'),
    ('<td>302132', '<td>920001', '沪深 A 股'),
    ('<td>000823', '<td>302132', '代码重复'),
    ('个股共2只', '个股共1只', '超过所属'),
    ('url=https://wap.', 'url=https://example.', '标识'),
])
def test_reject_wrong_body_meta_units_sector_and_rows(monkeypatch, before, after, reason):
    text = article()
    assert before in text
    # 故意保留推荐栏同日文字、正确来源和表格，不得用它们救正文失败。
    body, recommended = text.split('<aside>')
    mock_articles(monkeypatch, {URL: body.replace(before, after) + '<aside>' + recommended})
    with pytest.raises(ff.FlowFeedError, match=reason):
        ff.fetch_articles(AS_OF, [URL])


@pytest.mark.parametrize('turnover', ['0.00', '-', '--', '', '-1.20'])
def test_unconfirmed_turnover_retains_source_row_but_not_eligible(monkeypatch, turnover):
    from ashare.flow_watch import build_report

    # 即使正向资金和涨幅都很大，无法确认有换手也不能出现在资金板块或买入候选里。
    text = article().replace('302132', '600522').replace('<td>2.31</td>', f'<td>{turnover}</td>')
    mock_articles(monkeypatch, {URL: text})
    snapshot = ff.fetch_articles(AS_OF, [URL])
    assert len(snapshot['rows']) == snapshot['evidence']['articles'][0]['row_count'] == 2
    assert snapshot['rows'][0].get('quote_available') is False
    report = build_report(snapshot, as_of=AS_OF, next_trade_date='2024-12-02')
    assert report['status'] == 'no_candidates' and not report['candidates']
    assert report['counts']['eligible_rows'] == 1
    assert report['sectors'][0]['sample_net_yuan'] == -361147800
    assert report['sectors'][0]['source_all_board_net_yuan'] == -531200


@pytest.mark.parametrize('changed', [lambda h: h.replace('<div id="topbox">', '<div>'),
                                     lambda h: h.replace('<div id="ContentBody">', '<div>'),
                                     lambda h: h.replace(f'<p>电子行业资金流出榜', '<aside>电子行业资金流出榜'),
                                     lambda h: h.replace(f'<td>1.30</td>', ''),
                                     lambda h: h.replace(POS, '')])
def test_missing_evidence_or_damaged_table_is_not_empty_success(monkeypatch, changed):
    mock_articles(monkeypatch, {URL: changed(article())})
    with pytest.raises(ff.FlowFeedError):
        ff.fetch_articles(AS_OF, [URL])


@pytest.mark.parametrize('urls', [[], [URL, URL], [URL] * 32, URL, [URL.replace('https:', 'http:')],
                                   [URL+'?source=other'], [URL.replace('finance.', 'attacker.')],
                                   [URL.replace('20241129', '20241128')]])
def test_bad_urls_rejected_before_network(monkeypatch, urls):
    monkeypatch.setattr(ff, '_read', lambda *args: pytest.fail('不得发请求'))
    with pytest.raises(ff.FlowFeedError):
        ff.fetch_articles(AS_OF, urls)


@pytest.mark.parametrize('as_of', ['20241129', '2024-02-30', '', None])
def test_date_format_rejected_before_network(monkeypatch, as_of):
    monkeypatch.setattr(ff, '_read', lambda *args: pytest.fail('不得发请求'))
    with pytest.raises(ff.FlowFeedError, match='YYYY-MM-DD'):
        ff.fetch_snapshot(as_of)


def test_duplicate_source_sector_and_stock_are_not_merged(monkeypatch):
    for sector, message in [('电子', '重复行业'), ('通信', '代码重复')]:
        mock_articles(monkeypatch, {URL: article(), URL2: article(URL2, sector)})
        with pytest.raises(ff.FlowFeedError, match=message):
            ff.fetch_articles(AS_OF, [URL, URL2])


def test_all_or_nothing_including_later_article_and_explicit_zero(monkeypatch):
    primary = article().replace('-36114.78', '0.00').replace('净流出53.12万元', '净流入0.12亿元')
    mock_articles(monkeypatch, {URL: primary, URL2: article(URL2, '通信').replace('万元）', '亿元）')})
    assert ff.fetch_articles(AS_OF, [URL])['sector_totals']['电子'] == 12000000
    assert ff.fetch_articles(AS_OF, [URL])['rows'][1]['net_yuan'] == 0
    with pytest.raises(ff.FlowFeedError, match='表头'):
        ff.fetch_articles(AS_OF, [URL, URL2])


def market_row(code, net):
    return dict(f2=8.42, f3=1.23, f5=88000, f12=code, f13=0 if code[0] in '03' else 1, f14='测试证券',
                f62=net, f100='半导体', f124=CLOSE, f297='20241129')


def market_pages():
    return {1: dict(rc=0, data=dict(total=3, diff=[market_row('000823', '-36114.78'), market_row('302132', 0)])),
            2: dict(rc=0, data=dict(total=3, diff=[market_row('603986', 1018572944)]))}


def market_mock(monkeypatch, pages):
    calls = []
    monkeypatch.setattr(ff, '_PAGE_SIZE', 2)
    monkeypatch.setattr(ff, '_MIN_TOTAL', 2)

    def read(url, params, deadline):
        assert url == ff._MARKET and params['fs'] == ff._FS
        assert params['fid'] == 'f12' and params['po'] == 0 and params['fltt'] == 2
        calls.append(params['pn'])
        return json.dumps(pages[params['pn']]).encode()

    monkeypatch.setattr(ff, '_read', read)
    return calls


def test_market_complete_all_pages_dates_exchanges_signs_and_distinct_units(monkeypatch):
    calls = market_mock(monkeypatch, market_pages())
    monkeypatch.setattr(ff, '_discover', lambda *args: pytest.fail('全行情可用，不应混入新闻'))
    snapshot = ff.fetch_snapshot(AS_OF)
    assert calls == [1, 2] and snapshot['coverage'] == 'full'
    assert snapshot['evidence']['pages'] == 2 and snapshot['evidence']['reported_total'] == 3
    assert [(r['code'], r['exchange'], r['net_yuan']) for r in snapshot['rows']] == [
        ('000823', 'SZ', -36114.78), ('302132', 'SZ', 0), ('603986', 'SH', 1018572944)]
    assert all(r['trade_date'] == AS_OF and r['quote_time'] == AS_OF+'T15:05:00+08:00'
               and r['pct_change'] == 1.23 and r['sector'] == '半导体' for r in snapshot['rows'])
    assert 'sector_totals' not in snapshot


@pytest.mark.parametrize(('field', 'new', 'expected'), [
    ('f297', '20241128', '行交易日'), ('f124', CLOSE-6*60, '非目标日'), ('f124', CLOSE-86400, '非目标日'),
    ('f124', None, '时间戳'), ('f62', 'NaN', '非有效数值'), ('f3', 'inf', '非有效数值'),
    ('f12', '600000', '交易所不一致'), ('f12', '920001', '沪深 A 股'), ('f100', '光刻机概念', '概念'),
])
def test_market_reject_stale_undated_intraday_identity_and_denominations(monkeypatch, field, new, expected):
    pages = market_pages()
    pages[1]['data']['diff'][0][field] = new
    calls = market_mock(monkeypatch, pages)
    with pytest.raises(ff.FlowFeedError, match=expected):
        ff._market_snapshot(DAY, time.monotonic()+3)
    assert calls == [1]  # 无需其余几十页即可判错


@pytest.mark.parametrize('mutate', [lambda p: p[2]['data']['diff'].clear(),
                                    lambda p: p[2]['data'].update(total=4),
                                    lambda p: p[2]['data']['diff'].__setitem__(0, p[1]['data']['diff'][0]),
                                    lambda p: p[2]['data']['diff'][0].pop('f62'),
                                    lambda p: p[2].update(rc=5),
                                    lambda p: p[1]['data'].update(total=999999)])
def test_market_incomplete_wrong_page_and_changed_schema_no_full_snapshot(monkeypatch, mutate):
    pages = market_pages()
    mutate(pages)
    market_mock(monkeypatch, pages)
    with pytest.raises(ff.FlowFeedError):
        ff._market_snapshot(DAY, time.monotonic()+3)


@pytest.mark.parametrize('fields', [dict(f2='-', f3='-', f62='-', f297='20240101', f124=None),
                                    dict(f100='-'), dict(f62=None), dict(f5=0)])
def test_market_unquoted_nulls_or_nontraded_never_zero(monkeypatch, fields):
    pages = market_pages()
    pages[1]['data']['diff'][1].update(fields)
    market_mock(monkeypatch, pages)
    snap = ff._market_snapshot(DAY, time.monotonic()+3)
    assert snap['coverage'] == 'partial' and sum(snap['evidence']['excluded'].values()) == 1
    assert [r['code'] for r in snap['rows']] == ['000823', '603986'] and '未作为零' in snap['coverage_note']


def test_discover_uses_sort_key_not_edited_showtime_and_verifies_body(monkeypatch):
    calls = []
    target = int(datetime(2024, 11, 29, 17, tzinfo=ff._SH).timestamp()) * 10**6

    def read(url, params, deadline):
        if url == ff._MARKET:
            raise ff.FlowFeedError('HTTP 503')
        if url == URL:
            return article().encode()
        assert url == ff._NEWS
        pn = params['page_index']
        calls.append(pn)
        base = target + (24-pn)*300*10**6
        rows = [dict(realSort=str(base+10000), showTime=AS_OF+' 16:59:00', code='123'),
                dict(realSort=str(base+100), showTime=AS_OF+' 19:30:00', code='124')]
        if pn == 24:
            rows[0].update(code=URL[-23:-5], title='电子行业资金流入榜', mediaName='证券时报网', summary=DATE_TEXT)
        return json.dumps(dict(code='1', data=dict(page_index=pn, list=rows))).encode()

    monkeypatch.setattr(ff, '_read', read)
    snapshot = ff.fetch_snapshot(AS_OF)
    assert snapshot['coverage'] == 'partial' and snapshot['evidence']['primary_error'] == 'HTTP 503'
    assert snapshot['evidence']['discovery_pages'] == sorted(calls) and len(calls) <= 11
    assert snapshot['evidence']['articles'][0]['url'] == URL and '不跨源拼接' in snapshot['coverage_note']


def discovered(monkeypatch, mapping):
    def read(url, params, deadline):
        if url == ff._MARKET:
            raise ff.FlowFeedError('HTTP 503')
        return mapping[url].encode()
    monkeypatch.setattr(ff, '_read', read)
    monkeypatch.setattr(ff, '_discover', lambda day, deadline: (sorted(mapping), [24]))


def test_discovered_candidate_without_valid_tables_is_skipped_not_fatal(monkeypatch):
    # 2026-12-03：栏目发现的食品饮料一文正文没有榜单，原子校验让其余 7 篇也作废。
    bad = article(URL, '通信').replace('通信行业资金流出榜', '计算机行业资金流出榜')
    discovered(monkeypatch, {URL: bad, URL2: article(URL2)})
    snapshot = ff.fetch_snapshot(AS_OF)
    assert [a['url'] for a in snapshot['evidence']['articles']] == [URL2] and snapshot['source_url'] == URL2
    (skip,) = snapshot['evidence']['skipped_articles']
    assert skip['url'] == URL and '标题不一致' in skip['reason']
    assert '1 篇候选未通过核验' in snapshot['coverage_note'] and snapshot['sector_totals'] == {'电子': -531200}
    with pytest.raises(ff.FlowFeedError, match='标题不一致'):
        ff.fetch_articles(AS_OF, [URL, URL2])  # 显式指定的文章仍是全有或全无


def test_discovered_candidates_all_invalid_still_fail_with_reasons(monkeypatch):
    discovered(monkeypatch, {URL: article().replace(POS, ''), URL2: article(URL2).replace('（数据宝）', '')})
    with pytest.raises(ff.FlowFeedError, match=r'东财全行情：HTTP 503；数据宝：候选原文均未通过核验.*署名'):
        ff.fetch_snapshot(AS_OF)


@pytest.mark.parametrize('news', [dict(code='1', data=dict(page_index=0, list=[])),
                                  dict(code='1', data=dict(page_index=32, list=[dict(showTime=AS_OF+' 16:00:00')])),
                                  dict(code='1', data=dict(page_index=32, list=[dict(showTime='?')])),
                                  {'code': '0'}, None])
def test_errors_from_both_sources_are_visible(monkeypatch, news):
    def read(url, params, deadline):
        if url == ff._MARKET:
            raise ff.FlowFeedError('网络错误 ReadTimeout')
        return json.dumps(news).encode()
    monkeypatch.setattr(ff, '_read', read)
    with pytest.raises(ff.FlowFeedError, match=r'东财全行情：网络错误 ReadTimeout；数据宝：'):
        ff.fetch_snapshot(AS_OF)


def test_timed_out_provider_does_not_reveal_transport_details(monkeypatch):
    def timeout(*a, **kw):
        assert kw['allow_redirects'] is False and max(kw['timeout']) <= 3.5
        raise requests.Timeout('private proxy settings')
    monkeypatch.setattr(ff.requests, 'get', timeout)
    with pytest.raises(ff.FlowFeedError, match='网络错误 Timeout') as e:
        ff.fetch_articles(AS_OF, [URL])
    assert 'private proxy settings' not in str(e.value)
    with pytest.raises(ff.FlowFeedError, match='总时限'):
        ff._read(URL, None, time.monotonic()-1)


def test_close_stamp_tolerates_small_local_clock_lag():
    from datetime import datetime, timedelta
    sh = ff._SH
    now = datetime.now(sh)
    day = now.date()
    if now.hour < 15:
        pytest.skip("needs a post-close wall clock")
    ff._check_close(now + timedelta(seconds=5), day)
    with pytest.raises(ff.FlowFeedError, match="收盘时间"):
        ff._check_close(now + timedelta(minutes=10), day)


def test_close_stamp_still_rejects_wrong_day_or_pre_close():
    from datetime import datetime
    sh = ff._SH
    with pytest.raises(ff.FlowFeedError):
        ff._check_close(datetime(2026, 11, 30, 14, 59, 59, tzinfo=sh), datetime(2026, 11, 30).date())
    with pytest.raises(ff.FlowFeedError):
        ff._check_close(datetime(2026, 11, 27, 15, 30, tzinfo=sh), datetime(2026, 11, 30).date())
