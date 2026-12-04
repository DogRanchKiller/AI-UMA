"""离线合约：带日期的收盘证据 → 可重放的同日成品；坏数据绝不顶掉好成品。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path

import pytest

from ashare import flow_calendar as cal, flow_feed as feed

ENTRY = Path(__file__).resolve().parents[1] / 'scripts' / '18_flow_watch.py'
SPEC = spec_from_file_location('daily_flow_cli', ENTRY)
cli = module_from_spec(SPEC)
SPEC.loader.exec_module(cli)
DAY = '2026-11-30'
NOW = datetime.fromisoformat(DAY + 'T19:00:00+08:00')
URL = 'https://data.eastmoney.com/zjlx/detail.html'
ARTICLE = 'https://finance.eastmoney.com/a/202611303942921526.html'
SECOND_ARTICLE = 'https://finance.eastmoney.com/a/202611303942924487.html'


def sample_rows(day, codes, pct):
    return [{'code': code, 'name': '浦发银行' if code == '600000' else '主板样本', 'sector': '银行',
             'exchange': feed._exchange(code), 'net_yuan': 1_000_000 + i, 'pct_change': pct, 'trade_date': day}
            for i, code in enumerate(codes)]


def snapshot(day=DAY, codes=('600000',), coverage='partial', *, pct=2):
    # 只保留给定合格报价，余下行列为采集器报告的缺项；数据为离线合成，不取线上行情。
    rows = sample_rows(day, codes, pct)
    for row in rows:
        row.update(source_url=f'https://data.eastmoney.com/zjlx/{row["code"]}.html', quote_time=day + 'T15:00:00+08:00')
    excluded = {'部分报价/资金/行业字段为空': 4000 - len(rows)} if len(rows) < 4000 else {}
    return {'as_of': day, 'source': '东方财富·沪深A股个股资金流', 'source_url': URL,
            'coverage': coverage, 'coverage_note': '东财沪深 A 股 40 页；离线测试夹具', 'rows': rows,
            'evidence': {'trade_date': day, 'timezone': 'Asia/Shanghai', 'close_verified': True,
                         'api_url': feed._MARKET, 'field_reference': feed._MAPPING, 'scope_filter': feed._FS,
                         'date_fields': 'f297=交易日；f124=报价时间(Unix秒)', 'units': 'f62=主力净流入元；fltt=2 的 f3=百分点',
                         'industry_field': 'f100=东方财富所属行业（非概念）', 'pages': 40, 'reported_total': 4000, 'excluded': excluded}}


def market_snapshot(*, pct=2):
    codes = [f'{i:06d}' for i in range(1, 2001)] + [str(600000 + i) for i in range(2000)]
    return snapshot(codes=codes, coverage='full', pct=pct)


def article_snapshot(urls=(ARTICLE,)):
    articles, totals, rows = [], {}, []
    for url in urls:
        code, sector = ('600001', '通信') if url == SECOND_ARTICLE else ('600000', '电子')
        (row,) = sample_rows(DAY, [code], 2)
        row.update(sector=sector, source_url=url)
        rows.append(row)
        articles.append({'trade_date': DAY, 'url': url, 'sector': sector, 'row_count': 1, 'sector_members': 2,
                         'title': sector + '行业资金流向', 'rank_tables': ['流向排名'], 'funds_header': '主力资金流量（万元）',
                         'industry_classification': '申万一级', 'publisher': '证券时报网·数据宝（东方财富转载）',
                         'published_at': DAY + 'T07:20:00Z', 'sector_net_yuan': 2_000_000})
        totals[sector] = 2_000_000
    return {'as_of': DAY, 'source': '证券时报·数据宝（东方财富转载）', 'source_url': urls[0], 'coverage': 'partial',
            'coverage_note': '已核申万行业原文样本，离线测试', 'rows': rows, 'sector_totals': totals,
            'evidence': {'trade_date': DAY, 'timezone': 'Asia/Shanghai', 'close_verified': True, 'articles': articles,
                         'units': '表头万元×10000=元；涨跌幅为百分点'}}


def save_input(tmp_path, snap):
    path = tmp_path / 'input.json'
    path.write_text(json.dumps(snap, ensure_ascii=False), encoding='utf-8-sig')
    return path


def run(capsys, tmp_path, *args, now=NOW):
    code = cli.main(['--output-dir', str(tmp_path / 'out'), *map(str, args)], now=now)
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(('last', 'opening'), [
    ('2026-01-01', '2026-01-05'), ('2026-02-13', '2026-02-24'), ('2026-04-03', '2026-04-07'),
    ('2026-04-30', '2026-05-06'), ('2026-06-18', '2026-06-22'), ('2026-09-24', '2026-09-28'),
    ('2026-09-30', '2026-10-08'), ('2026-11-27', '2026-11-30'), ('2026-11-30', '2026-12-01'),
    ('2026-12-31', None), ('2027-01-04', None),
])
def test_next_session_does_not_guess_weekdays_or_cross_calendar_gaps(last, opening):
    actual = cal.next_trade_date(date.fromisoformat(last))
    assert (actual.isoformat() if actual is not None else None) == opening


def test_contiguous_new_annual_notice_supports_cross_year(monkeypatch):
    # 合成次年公告仅验证维护入口，不作真实 2027 休市安排。
    monkeypatch.setitem(cal.NOTICES, 2027, cal.AnnualNotice('fixture:next-year', (('01-01', '01-04'),)))
    assert cal.next_trade_date(date(2026, 12, 31)) == date(2027, 1, 5)


@pytest.mark.parametrize(('target', 'now', 'status', 'expected_code'), [
    ('2026-11-30', '2026-11-30T06:59:59Z', 'not_closed', 0),
    ('2026-12-01', '2026-11-30T12:00:00Z', 'future_date', 1),
    ('2026-02-14', '2026-11-30T12:00:00Z', 'non_trading_day', 0),  # 春节调休周六，交易所仍休市
    ('2026-10-02', '2026-11-30T12:00:00Z', 'non_trading_day', 0),
    ('2025-11-28', '2026-11-30T12:00:00Z', 'unknown_calendar', 1),
])
def test_blocked_days_never_fetch_or_publish(capsys, tmp_path, monkeypatch, target, now, status, expected_code):
    monkeypatch.setattr(cli, '_fetch', lambda *a: pytest.fail('门控前不应采集数据'))
    code, reply = run(capsys, tmp_path, '--as-of', target, now=datetime.fromisoformat(now))
    assert (code, reply['status'], reply['publication']) == (expected_code, status, 'skipped')
    assert reply['attempt'] is None and not (tmp_path / 'out').exists()
    assert '未读取或发布名单' in reply['read_note']
    scheduled = target + 'T15:00:00+08:00' if status in {'not_closed', 'future_date'} else None
    assert reply['close_at'] == scheduled


def test_exact_close_uses_shanghai_time_not_machine_local_time():
    assert cal.close_gate(date.fromisoformat(DAY), datetime(2026, 11, 30, 7, tzinfo=timezone.utc))[0] == 'closed'
    with pytest.raises(ValueError, match='时区'):
        cal.close_gate(date.fromisoformat(DAY), datetime(2026, 11, 30, 17))


def test_default_uses_shanghai_date_even_when_utc_date_still_sunday(tmp_path, capsys):
    _, reply = run(capsys, tmp_path, now=datetime.fromisoformat('2026-11-29T18:00:00Z'))
    assert (reply['as_of'], reply['status']) == (DAY, 'not_closed')


@pytest.mark.parametrize('options', [('--as-of', '20261130'), ('--as-of', '2026-02-30'), ('--limit', '0'),
                                      ('--limit', '-2'), ('--input', 'local', '--article-url', URL)])
def test_incompatible_or_malformed_arguments_stop_before_writing(tmp_path, options):
    with pytest.raises(SystemExit) as exc:
        cli.main(['--output-dir', str(tmp_path / 'out'), *options], now=NOW)
    assert exc.value.code == 2 and not (tmp_path / 'out').exists()


@pytest.mark.parametrize(('field', 'bad'), [('trade_date', '2026-11-27'), ('close_verified', 'true'),
                                           ('timezone', 'UTC')])
def test_untrusted_summary_date_is_not_a_close_proof(field, bad):
    s = snapshot()
    s['evidence'][field] = bad
    with pytest.raises(ValueError, match='收盘来源证据'):
        cli.verify_close(s, DAY, NOW)


@pytest.mark.parametrize('stamp', [DAY + 'T14:59:59+08:00', DAY + 'T23:59:00+08:00',
                                  DAY + 'T15:00:00', '2026-11-27T15:00:00+08:00', None])
def test_each_quote_requires_same_day_close_as_of_run_time(stamp):
    s = snapshot(codes=('600000', '600001'))
    s['rows'][1]['quote_time'] = stamp
    with pytest.raises(ValueError, match='来源时间'):
        cli.verify_close(s, DAY, NOW)


def test_each_article_row_links_back_to_a_dated_close_article():
    s = article_snapshot()
    article = s['evidence']['articles'][0]
    cli.verify_close(s, DAY, NOW)
    s['rows'][0].update(source_url=SECOND_ARTICLE, quote_time=DAY + 'T15:00:00+08:00')
    with pytest.raises(ValueError, match='对应的收盘文章'):
        cli.verify_close(s, DAY, NOW)
    s['rows'][0]['source_url'] = ARTICLE
    article['published_at'] = DAY + 'T14:55:00+08:00'
    with pytest.raises(ValueError, match='来源时间'):
        cli.verify_close(s, DAY, NOW)


@pytest.mark.parametrize('url', [ARTICLE.replace('20261130', '20261127'), ARTICLE + '?src=other',
                                ARTICLE + '#frag', ARTICLE.replace('https:', 'http:'),
                                ARTICLE.replace('finance.', 'wrong.')])
def test_article_date_must_match_real_provider_url_even_when_all_labels_and_quotes_agree(url):
    s = article_snapshot((url,))
    s['rows'][0]['quote_time'] = DAY + 'T15:59:00+08:00'
    with pytest.raises(ValueError, match='交易日期吻合'):
        cli.verify_close(s, DAY, NOW)


@pytest.mark.parametrize(('mutate', 'reason'), [
    (lambda s: s.update(coverage='full'), '局部'),
    (lambda s: s['evidence'].update(articles=[]), '局部'),
    (lambda s: s['evidence'].update(api_url=URL), '局部'),
    (lambda s: s['evidence'].update(units='成交额为万元；换手为百分点'), '单位'),
    (lambda s: s['evidence'].pop('units'), '单位'),
    (lambda s: s['evidence']['articles'][0].update(funds_header='成交额（亿元）'), '表头'),
    (lambda s: s['evidence']['articles'][0].pop('funds_header'), '表头'),
    (lambda s: s['evidence']['articles'][0].update(industry_classification='概念'), '申万一级'),
    (lambda s: s['evidence']['articles'][0].update(publisher='来源不明'), '发布方'),
    (lambda s: s['evidence']['articles'][0].update(trade_date='2026-11-27'), '交易日期'),
    (lambda s: s['evidence']['articles'][0].update(sector=''), '缺少所属行业'),
    (lambda s: s['evidence']['articles'].append(dict(s['evidence']['articles'][0])), '唯一'),
    (lambda s: s.update(source_url=SECOND_ARTICLE), '快照来源'),
    (lambda s: s['rows'][0].update(sector='通信', quote_time=DAY + 'T15:00:00+08:00'), '同行业'),
    (lambda s: s['evidence']['articles'][0].update(row_count=2), '行数'),
    (lambda s: s['evidence']['articles'][0].pop('row_count'), '行数'),
    (lambda s: s['evidence']['articles'][0].pop('sector_net_yuan'), '原文净额'),
    (lambda s: s.pop('sector_totals'), '行业原文净额'),
    (lambda s: s['sector_totals'].update(电子=999), '净额'),
    (lambda s: s['evidence'].pop('articles'), '逐篇原文'),
])
def test_article_proofs_are_independent_and_bound_to_the_claimed_rows(mutate, reason):
    s = article_snapshot()
    mutate(s)
    with pytest.raises(ValueError, match=reason):
        cli.verify_close(s, DAY, NOW)


def test_matching_article_and_stock_labels_cannot_turn_a_theme_into_an_industry():
    s = article_snapshot()
    s['rows'][0]['sector'] = s['evidence']['articles'][0]['sector'] = '机器人概念'
    s['sector_totals']['机器人概念'] = s['sector_totals'].pop('电子')
    with pytest.raises(ValueError, match='申万一级'):
        cli.verify_close(s, DAY, NOW)


def test_equivalent_width_and_spacing_in_canonical_proof_preserve_its_meaning():
    s = article_snapshot()
    s['evidence']['articles'][0]['funds_header'] = '主力资金流量 ( 万元 )'
    cli.verify_close(s, DAY, NOW)
    s = snapshot()
    s['evidence']['units'] = 'f62 = 主力净流入元; fltt=2 的 f3 = 百分点'
    cli.verify_close(s, DAY, NOW)


def test_article_can_preserve_fractional_yuan_but_not_nonfinite_or_boolean_amounts():
    s = article_snapshot()
    for amount in (0.125, float('nan'), float('inf'), True):
        s['sector_totals']['电子'] = s['evidence']['articles'][0]['sector_net_yuan'] = amount
        if type(amount) is float and amount == 0.125:
            cli.verify_close(s, DAY, NOW)
        else:
            with pytest.raises(ValueError, match='净额'):
                cli.verify_close(s, DAY, NOW)


def test_a_quote_timestamp_cannot_turn_an_article_into_a_market_funds_row(tmp_path, capsys):
    s = snapshot()
    s['rows'][0]['source_url'] = ARTICLE
    code, reply = run(capsys, tmp_path, '--input', save_input(tmp_path, s))
    assert (code, reply['error_kind'], reply['publication']) == (1, 'evidence', 'attempt_only')
    assert '逐券来源' in reply['status_note'] and reply['current'] is None


@pytest.mark.parametrize(('url', 'keep_api'), [('https://example.invalid/raw', False), (URL, False), (URL, True)])
def test_partial_without_full_market_provenance_never_publishes(tmp_path, capsys, url, keep_api):
    s = snapshot()
    s.update(source='自报已核资金', source_url=url)
    # 模拟旧输入：真实格式的收盘时间、同行当日、净额和百分比不证明资金来源。
    s['evidence'] = {k: s['evidence'][k] for k in ('trade_date', 'timezone', 'close_verified')}
    if keep_api:
        s['evidence']['api_url'] = feed._MARKET  # 只复制域名，没有市场、字段及分页证明也不行。
    code, first = run(capsys, tmp_path, '--input', save_input(tmp_path, s))
    assert (code, first['status'], first['publication'], first['current']) == (1, 'insufficient_data', 'attempt_only', None)
    _, valid = run(capsys, tmp_path, '--input', save_input(tmp_path, article_snapshot()))
    code, retry = run(capsys, tmp_path, '--input', save_input(tmp_path, s))
    assert (code, retry['error_kind'], retry['publication']) == (1, 'evidence', 'retained')
    assert retry['current'] == valid['current'] and retry['attempt'] != retry['current']


def test_row_date_mismatch_fails_the_snapshot_not_just_one_rank():
    s = snapshot()
    s['rows'][0]['trade_date'] = '2026-11-27'
    with pytest.raises(ValueError, match='行交易日期'):
        cli.verify_close(s, DAY, NOW)


def test_replay_writes_a_verified_pair_original_bytes_and_idempotent_pointer(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, '_fetch', lambda *a: pytest.fail('--input 应完全离线'))
    src = save_input(tmp_path, snapshot(codes=('600000', '600001')))
    code, reply = run(capsys, tmp_path, '--as-of', DAY, '--input', src, '--limit', 1)
    assert (code, reply['status'], reply['publication']) == (0, 'ok', 'published')
    live, manifest = reply['current'], Path(reply['manifest'])
    assert manifest.parent.name == DAY
    pointer = manifest.read_bytes()
    assert json.loads(pointer)['version'] == live['version']
    assert Path(live['snapshot']).read_bytes() == src.read_bytes()
    report = json.loads(Path(live['json']).read_text(encoding='utf-8'))
    text = Path(live['markdown']).read_text(encoding='utf-8')
    assert report['calendar']['close_at'] == reply['close_at'] == DAY + 'T15:00:00+08:00'
    assert '上海收盘门槛：15:00' in text
    assert len(report['candidates']) == 1 and report['next_trade_date'] == '2026-12-01'
    assert report['candidates'][0]['code'] in text and cal.NOTICES[2026].source_url in text
    code, second = run(capsys, tmp_path, '--input', live['snapshot'], '--limit', 1)
    assert code == 0 and second['publication'] == 'unchanged' and second['current'] == live
    assert manifest.read_bytes() == pointer and len(list((manifest.parent / 'versions').iterdir())) == 1


def test_identical_verified_partial_input_can_recompute_with_different_limit(tmp_path, capsys):
    s = snapshot(codes=('600000', '600001', '600002'))
    src = save_input(tmp_path, s)
    _, first = run(capsys, tmp_path, '--input', src, '--limit', '1')
    old = first['current']
    previous = json.loads(Path(old['json']).read_bytes())
    # Same verified snapshot, different JSON key order/whitespace/BOM: not new market evidence.
    src.write_text(json.dumps(s, sort_keys=True), encoding='utf-8')
    code, second = run(capsys, tmp_path, '--input', src, '--limit', '5')
    current = second['current']
    assert code == 0 and second['publication'] == 'published' and second['attempt'] == current
    assert old['version'] != current['version'] and len(previous['candidates']) == 1
    assert json.loads(Path(old['json']).read_bytes()) == previous  # 旧成品不被覆盖
    revised = json.loads(Path(current['json']).read_bytes())
    assert revised['limit'] == 5 and len(revised['candidates']) == 3
    assert json.loads(Path(second['manifest']).read_bytes())['version'] == current['version']
    _, repeated = run(capsys, tmp_path, '--input', src, '--limit', '5')
    assert repeated['publication'] == 'unchanged'


def test_same_article_facts_can_gain_proof_but_not_lose_it_or_replace_amounts(tmp_path, capsys):
    s = article_snapshot((ARTICLE, SECOND_ARTICLE))
    src = save_input(tmp_path, s)
    _, initial = run(capsys, tmp_path, '--input', src)
    older = src.read_bytes()
    s['rows'].reverse()
    s['source_url'] = SECOND_ARTICLE
    s['evidence']['articles'].reverse()
    s['coverage_note'] += '；已核当日换手。'
    s['rows'][0]['turnover_pct'] = 2.5
    s['evidence']['articles'][0]['turnover_header'] = '换手率（%）'
    _, richer = run(capsys, tmp_path, '--input', save_input(tmp_path, s))
    assert richer['publication'] == 'published' and richer['current'] != initial['current']
    s['rows'][0]['net_yuan'] += 1
    _, modified = run(capsys, tmp_path, '--input', save_input(tmp_path, s))
    assert modified['publication'] == 'retained' and modified['current'] == richer['current']
    src.write_bytes(older)
    _, downgrade = run(capsys, tmp_path, '--input', src)
    assert downgrade['publication'] == 'retained' and downgrade['current'] == richer['current']


@pytest.mark.parametrize('mutate', [lambda s: s['evidence'].update(api_url='https://example.net'),
    lambda s: s['evidence'].pop('date_fields'), lambda s: s['evidence'].update(units='元'),
    lambda s: s['evidence'].update(units='f62=成交额（万元）；f3=换手率'),
    lambda s: s['evidence'].update(industry_field='f100=概念'), lambda s: s['rows'][0].update(sector='芯片概念'),
    lambda s: s['evidence'].update(date_fields='f297=抓取日；f124=运行时间'),
    lambda s: s['evidence'].update(pages=1), lambda s: s['evidence'].update(reported_total=3),
    lambda s: s['evidence'].update(excluded={'缺项': 3998}), lambda s: s['rows'].pop(),
    lambda s: s['rows'][0].update(exchange='SH'), lambda s: s['rows'][0].update(source_url=ARTICLE),
    lambda s: s['rows'][0].update(code='not-a-code'), lambda s: s['rows'].reverse()])
def test_full_market_must_match_exact_source_counts_and_unique_instrument_proofs(mutate):
    s = market_snapshot()
    mutate(s)
    with pytest.raises(ValueError):
        cli.verify_close(s, DAY, NOW)


@pytest.mark.parametrize('market', [snapshot, market_snapshot])
def test_market_cannot_supply_independent_article_sector_totals(market):
    s = market()
    s['sector_totals'] = {'银行': 999_999_999_999}
    with pytest.raises(ValueError, match='不提供独立行业合计'):
        cli.verify_close(s, DAY, NOW)


def test_real_reported_exclusions_make_a_market_partial_not_full():
    s = market_snapshot()
    s['rows'].pop()
    s['coverage'] = 'partial'
    s['evidence']['excluded'] = {'未取得完整交易字段': 1}
    cli.verify_close(s, DAY, NOW)
    s['coverage'] = 'full'
    with pytest.raises(ValueError, match='覆盖声明'):
        cli.verify_close(s, DAY, NOW)


def test_two_rows_cannot_claim_full_or_replace_valid_article_archive(tmp_path, capsys):
    original = article_snapshot((ARTICLE, SECOND_ARTICLE))
    _, good = run(capsys, tmp_path, '--input', save_input(tmp_path, original))
    bogus = market_snapshot()
    bogus['rows'] = bogus['rows'][:2]
    original.update(coverage='full')
    for s in (original, snapshot(coverage='full'), bogus):
        code, attempt = run(capsys, tmp_path, '--input', save_input(tmp_path, s))
        assert (code, attempt['publication'], attempt['error_kind']) == (1, 'retained', 'evidence')
        assert attempt['current'] == good['current']


def test_valid_no_candidates_is_not_a_data_failure(tmp_path, capsys):
    code, reply = run(capsys, tmp_path, '--input', save_input(tmp_path, snapshot(pct=-1)))
    assert (code, reply['status'], reply['publication']) == (0, 'no_candidates', 'published')
    report = json.loads(Path(reply['current']['json']).read_text(encoding='utf-8'))
    assert report['counts']['eligible_rows'] == 1 and report['candidates'] == []


@pytest.mark.parametrize(('raw', 'kind'), [
    (b'not-json', 'input'), (b'{"as_of":"x","as_of":"y"}', 'input'), (b'{"v":NaN}', 'input'),
    (json.dumps(snapshot(day='2026-11-27')).encode(), 'evidence'), (json.dumps(snapshot(codes=())).encode(), 'evidence'),
])
def test_invalid_input_is_archived_for_diagnosis_not_installed_as_current(tmp_path, capsys, raw, kind):
    src = tmp_path / 'bad.json'
    src.write_bytes(raw)
    code, reply = run(capsys, tmp_path, '--input', src)
    assert (code, reply['status'], reply['error_kind'], reply['publication']) == (1, 'insufficient_data', kind, 'attempt_only')
    assert reply['current'] is None and not (tmp_path / 'out' / DAY / 'current.json').exists()
    assert Path(reply['attempt']['snapshot']).read_bytes() == raw
    assert 'attempt.markdown' in reply['read_note']
    assert '证据不足' in Path(reply['attempt']['markdown']).read_text(encoding='utf-8')


def test_all_fallback_routes_report_an_error_without_manufacturing_snapshot(tmp_path, capsys, monkeypatch):
    def unavailable(day, urls):
        raise RuntimeError('所有来源核验失败')
    monkeypatch.setattr(cli, '_fetch', unavailable)
    code, reply = run(capsys, tmp_path)
    assert code == 1 and reply['error_kind'] == 'feed' and reply['attempt']['snapshot'] is None
    assert '所有来源核验失败' in reply['status_note'] and reply['manifest'] is None


def test_explicit_article_urls_replace_auto_fetch(tmp_path, capsys, monkeypatch):
    calls = []

    def articles(day, urls):
        calls.append((day, urls))
        return article_snapshot(tuple(urls))

    monkeypatch.setattr(feed, 'fetch_snapshot', lambda day: pytest.fail('不应混入自动源'))
    monkeypatch.setattr(feed, 'fetch_articles', articles)
    code, reply = run(capsys, tmp_path, '--article-url', ARTICLE, '--article-url', SECOND_ARTICLE)
    assert calls == [(DAY, [ARTICLE, SECOND_ARTICLE])] and code == 0 and reply['status'] == 'ok'


@pytest.mark.parametrize('wrong_source', [snapshot, article_snapshot])
def test_explicit_article_cannot_silently_substitute_other_input(tmp_path, capsys, monkeypatch, wrong_source):
    monkeypatch.setattr(cli, '_fetch', lambda *args: wrong_source())
    code, reply = run(capsys, tmp_path, '--article-url', SECOND_ARTICLE)
    assert code == 1 and reply['error_kind'] == 'evidence' and reply['current'] is None
    assert '明确指定的来源' in reply['status_note']


def test_partial_then_full_can_upgrade_but_partial_or_error_never_downgrades(tmp_path, capsys):
    src = save_input(tmp_path, snapshot())
    _, first = run(capsys, tmp_path, '--input', src)
    save_input(tmp_path, market_snapshot(pct=-2))  # 全样本即使真空名单也比局部更完整
    _, full = run(capsys, tmp_path, '--input', src)
    assert full['publication'] == 'published' and full['status'] == 'no_candidates'
    assert first['current']['version'] != full['current']['version']
    manifest = Path(full['manifest'])
    pointer = manifest.read_bytes()
    for candidate, expected in [(snapshot(codes=('600000', '600001')), 'ok'), ({}, 'insufficient_data')]:
        save_input(tmp_path, candidate)
        _, result = run(capsys, tmp_path, '--input', src)
        assert (result['publication'], result['status']) == ('retained', expected)
        assert result['current'] == full['current'] and result['attempt'] != full['current']
        assert '不要作为本次新名单' in result['read_note']
        assert manifest.read_bytes() == pointer


def test_auto_rerun_with_more_articles_upgrades_despite_different_discovery_trail(tmp_path, capsys):
    first = article_snapshot()
    first['evidence'].update(primary_error='网络错误 ProxyError', discovery_pages=[23, 24],
                             skipped_articles=[{'url': SECOND_ARTICLE, 'reason': '缺流入/流出榜'}])
    src = save_input(tmp_path, first)
    _, initial = run(capsys, tmp_path, '--input', src)
    later = article_snapshot((ARTICLE, SECOND_ARTICLE))
    later['evidence'].update(primary_error='网络错误 ConnectionError', discovery_pages=[24, 25])
    save_input(tmp_path, later)
    _, bigger = run(capsys, tmp_path, '--input', src)
    assert initial['publication'] == 'published'
    assert bigger['publication'] == 'published' and bigger['current']['eligible_rows'] == 2
    save_input(tmp_path, first)
    _, smaller = run(capsys, tmp_path, '--input', src)
    assert smaller['publication'] == 'retained' and smaller['current'] == bigger['current']


def test_market_partial_with_more_rows_replaces_article_sample_but_never_the_reverse(tmp_path, capsys):
    src = save_input(tmp_path, article_snapshot((ARTICLE, SECOND_ARTICLE)))
    _, articles = run(capsys, tmp_path, '--input', src)
    save_input(tmp_path, snapshot())  # 全行情但只有 1 只有效：不比 2 只文章样本多
    _, thinner = run(capsys, tmp_path, '--input', src)
    assert thinner['publication'] == 'retained' and thinner['current'] == articles['current']
    save_input(tmp_path, snapshot(codes=('600000', '600001', '600002')))
    _, market = run(capsys, tmp_path, '--input', src)
    assert market['publication'] == 'published' and market['current']['eligible_rows'] == 3
    save_input(tmp_path, article_snapshot((ARTICLE, SECOND_ARTICLE)))
    _, back = run(capsys, tmp_path, '--input', src)
    assert back['publication'] == 'retained' and back['current'] == market['current']


def test_disjoint_partial_does_not_displace_another_but_verified_superset_can(tmp_path, capsys):
    src = save_input(tmp_path, article_snapshot())
    _, first = run(capsys, tmp_path, '--input', src)
    save_input(tmp_path, article_snapshot((SECOND_ARTICLE,)))
    _, unrelated = run(capsys, tmp_path, '--input', src)
    assert unrelated['publication'] == 'retained' and unrelated['current'] == first['current']
    save_input(tmp_path, article_snapshot((ARTICLE, SECOND_ARTICLE)))
    _, bigger = run(capsys, tmp_path, '--input', src)
    assert bigger['publication'] == 'published' and bigger['current']['eligible_rows'] == 2


def test_unknown_next_year_is_null_not_a_guessed_date(tmp_path, capsys):
    key = '2026-12-31'
    src = save_input(tmp_path, snapshot(day=key))
    code, result = run(capsys, tmp_path, '--as-of', key, '--input', src,
                       now=datetime.fromisoformat(key + 'T20:00:00+08:00'))
    assert code == 0 and result['next_trade_date'] is None
    text = Path(result['current']['markdown']).read_text(encoding='utf-8')
    assert '待下一年度交易所公告确认' in text


def test_atomic_switch_failure_keeps_previous_json_markdown_and_replayable_input(tmp_path, capsys, monkeypatch):
    src = save_input(tmp_path, snapshot())
    _, old = run(capsys, tmp_path, '--input', src)
    files = [Path(old['manifest']), *(Path(old['current'][key]) for key in ('json', 'markdown', 'snapshot'))]
    before = {p: p.read_bytes() for p in files}
    save_input(tmp_path, market_snapshot())
    with monkeypatch.context() as m:
        def interrupted(*args):
            raise OSError('模拟索引切换被中断')
        m.setattr(cli.os, 'replace', interrupted)
        code, failed = run(capsys, tmp_path, '--input', src)
    assert code == 2 and failed['status'] == 'run_error'
    assert {p: p.read_bytes() for p in files} == before
    _, retried = run(capsys, tmp_path, '--input', src)
    assert retried['publication'] == 'published' and retried['current']['coverage'] == 'full'


def test_corrupt_current_edition_is_not_silently_replaced(tmp_path, capsys):
    src = save_input(tmp_path, snapshot())
    _, result = run(capsys, tmp_path, '--input', src)
    pointer = Path(result['manifest'])
    old = pointer.read_bytes()
    Path(result['current']['markdown']).write_text('损坏', encoding='utf-8')
    save_input(tmp_path, market_snapshot())
    code, refused = run(capsys, tmp_path, '--input', src)
    assert code == 2 and '摘要不符' in refused['status_note'] and pointer.read_bytes() == old


def test_concurrent_attempts_cannot_downgrade_daily_pointer(tmp_path):
    from ashare.flow_watch import build_report

    def publish(kind):
        s = market_snapshot() if kind == 'full' else snapshot()
        cli.verify_close(s, DAY, NOW)
        report = build_report(s, as_of=DAY, next_trade_date='2026-12-01', limit=5)
        report['calendar'] = {'source_url': cal.NOTICES[2026].source_url}
        return cli.archive(tmp_path, report, cli._json_bytes(s))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish, ('full', 'partial')))
    current = json.loads((tmp_path / DAY / 'current.json').read_bytes())
    assert current['coverage'] == 'full'
    assert current['version'] == next(r['attempt']['version'] for r in results if r['attempt']['coverage'] == 'full')
    assert (tmp_path / DAY / current['markdown']).is_file() and (tmp_path / DAY / current['snapshot']).is_file()
