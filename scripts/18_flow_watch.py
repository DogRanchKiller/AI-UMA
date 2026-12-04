"""收盘资金观察：直接采集、--article-url 指定同日文章，或 --input 重放已核快照。

只读行情，不使用预测、回测或纸盘。标准输出是一条 JSON 回执：status 指本次（不是
旧版）的状态，attempt/current 指向不可变成品。按日的 current.json 是成品入口，读者
只需读取一次，再按里面相对于该日目录的路径打开。失败尝试不成为现行成品；
read_note 解释本次该读哪个版本，close_at 为交易日上海收盘门槛（非数据源发表时间）。
退出码：0 已处理（含休市/未收盘跳过）；1 无可用证据/日期未知或未来；2 参数或写盘错误。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import unicodedata
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from ashare.flow_calendar import CLOSE_TIME, NOTICES, SHANGHAI, close_gate, iso_date, is_trading_day, next_trade_date

DEFAULT_DIR = ROOT / 'data' / 'flow_watch'
EVALUATED = {'ok', 'no_candidates'}
# 对应生产快照的字段定义；仅文字宽度/空白不同等价，成交额、换手和概念不能代用。
MARKET_FIELDS = {'date_fields': 'f297=交易日；f124=报价时间(Unix秒)',
                 'units': 'f62=主力净流入元；fltt=2 的 f3=百分点', 'industry_field': 'f100=东方财富所属行业（非概念）'}
ARTICLE_FIELDS = {'funds_header': '主力资金流量（万元）', 'industry_classification': '申万一级',
                  'publisher': '证券时报网·数据宝（东方财富转载）'}
DISCOVERY_KEYS = ('primary_error', 'discovery_url', 'discovery_column', 'discovery_pages', 'skipped_articles')
READ_NOTE = {
    'published': '本次成品已发布，阅读 current.markdown；current.snapshot 可用于重放。',
    'unchanged': '与现行成品相同，不是新名单；需要查阅时读取 current.markdown。',
    'retained': '本次未更新名单。attempt 是本次尝试，仅供核查；current 是保留的同日旧版，不要作为本次新名单发送。',
    'attempt_only': '本次证据不足，无现行名单；阅读 attempt.markdown 查明原因，再以已核同日来源重跑。',
    'skipped': '日期门控未放行，未读取或发布名单，不沿用先前结果。',
    'not_published': '本次处理或写盘失败，未确认现行版本；不要把磁盘旧文件作为本次结果发送。',
}


def _json_bytes(obj) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + '\n').encode('utf-8')


def _read_snapshot(raw: bytes):
    def unique_keys(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError('快照 JSON 有重复字段')
        return result

    def bad_number(text):
        raise ValueError(f'无效 JSON 数字 {text}')

    return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=unique_keys, parse_constant=bad_number)


def _fetch(day, urls):
    # 门控与 --input 重放均不需联网、登录或初始化历史行情源。
    from ashare import flow_feed
    return flow_feed.fetch_articles(day, urls) if urls else flow_feed.fetch_snapshot(day)


def _looks_like_article(url):
    return isinstance(url, str) and 'finance.eastmoney.com/a/' in url.lower()


def _yuan_value(value):
    # 采集器 _yuan 可能返回小数元；布尔值、nan/inf 不是资金数值。
    return type(value) is int or type(value) is float and float('-inf') < value < float('inf')


def _definition(text):
    return ''.join(unicodedata.normalize('NFKC', text).split()) if isinstance(text, str) else None


def _fields_match(actual, required):
    return all(_definition(actual.get(key)) == _definition(value) for key, value in required.items())


def _article_sources(snapshot, proof, day, check_timestamp):
    if 'articles' not in proof:
        if _looks_like_article(snapshot.get('source_url')) or '数据宝' in str(snapshot.get('source', '')):
            raise ValueError('文章资金缺少逐篇原文证据，不能用行情时间替代')
        return None  # 逐股行情；不能混入转载文章资金行。
    articles = proof['articles']
    if not isinstance(articles, list) or not articles or 'api_url' in proof or snapshot.get('coverage') != 'partial':
        raise ValueError('文章证据必须是非空的独立局部来源，不能混充全市场行情')
    from ashare import flow_feed as feed  # 只复用原文 URL 和申万行业词表，不访问网络。
    if (snapshot.get('source') != '证券时报·数据宝（东方财富转载）'
            or not _fields_match(proof, {'units': '表头万元×10000=元；涨跌幅为百分点'})):
        raise ValueError('文章来源、资金换算或涨跌幅单位与生产口径不符')
    trade_date = iso_date(day)
    by_url = {}
    for article in articles:
        if not isinstance(article, dict) or article.get('trade_date') != day:
            raise ValueError('文章交易日期不符')
        url, sector = article.get('url'), article.get('sector')
        try:
            feed._article_url(url, trade_date)
        except feed.FlowFeedError as exc:
            raise ValueError('需提供唯一、与交易日期吻合的东财财经原文 URL') from exc
        if url in by_url:
            raise ValueError('需提供唯一、与交易日期吻合的东财财经原文 URL')
        if not isinstance(sector, str) or not sector.strip() or not _yuan_value(article.get('sector_net_yuan')):
            raise ValueError('文章来源缺少所属行业或原文净额')
        if sector not in feed._SECTORS or not _fields_match(article, ARTICLE_FIELDS):
            raise ValueError('文章发布方、资金表头或申万一级行业口径不符，不能把成交额或概念当成行业资金')
        check_timestamp(article.get('published_at'))
        by_url[url] = article
    if not isinstance(snapshot.get('source_url'), str) or snapshot['source_url'] not in by_url:
        raise ValueError('快照来源不属于本次已核收盘文章')
    return by_url


def _market_coverage(snapshot, proof, rows):
    # 采集与离线复核共用同一市场/字段/分页契约；常量匹配不取代总数、逐券来源及时间复核。
    from ashare import flow_feed as feed
    if (snapshot.get('source') != '东方财富·沪深A股个股资金流' or proof.get('api_url') != feed._MARKET
            or proof.get('field_reference') != feed._MAPPING
            or proof.get('scope_filter') != feed._FS or snapshot.get('source_url') != feed._RANK):
        raise ValueError('缺少可核的沪深全行情来源、市场或字段映射证据')
    if 'sector_totals' in snapshot:
        raise ValueError('行情逐股来源不提供独立行业合计，不能冒充原文行业净额')
    if not _fields_match(proof, MARKET_FIELDS):
        raise ValueError('行情交易日、收盘时间、主力元/涨跌百分点或行业字段口径不符')
    size, total, pages = feed._PAGE_SIZE, proof.get('reported_total'), proof.get('pages')
    excluded = proof.get('excluded')
    if (type(total) is not int or not feed._MIN_TOTAL <= total <= size * feed._MAX_PAGES
            or type(pages) is not int or pages != (total + size - 1) // size
            or not isinstance(excluded, dict) or any(type(n) is not int or n <= 0 for n in excluded.values())
            or len(rows) + sum(excluded.values()) != total
            or snapshot.get('coverage') != ('partial' if excluded else 'full')):
        raise ValueError('行情页数、源端总数、已取/排除行数与覆盖声明不一致')
    exchanges, previous_code = set(), ''
    for row in rows:
        code = row['code'] if isinstance(row, dict) and 'code' in row else None
        try:
            exchange = feed._exchange(code)
        except feed.FlowFeedError as exc:
            raise ValueError('行情明细缺可核的沪深 A 股代码') from exc
        if (code <= previous_code or row.get('exchange') != exchange
                or row.get('source_url') != f'https://data.eastmoney.com/zjlx/{code}.html'):
            raise ValueError('行情页内或跨页的代码顺序、归属交易所或逐券来源不一致')
        sector = row.get('sector')
        if not isinstance(sector, str) or sector.strip() in {'', '-', '--'} or '概念' in sector:
            raise ValueError('行情明细不是可核的东财所属行业，不能用概念替代')
        previous_code = code
        exchanges.add(exchange)
    if not excluded and exchanges != {'SH', 'SZ'}:
        raise ValueError('全量行情缺少沪深任一交易所')


def verify_close(snapshot, as_of: str, now: datetime, *, expected_article_urls=None) -> None:
    """拒绝把查询日期或下载时间当成交易日期；外部 --input 与自动快照采用同一门槛。"""
    if not isinstance(snapshot, dict) or snapshot.get('as_of') != as_of:
        raise ValueError('快照不是目标日数据，不沿用旧快照')
    proof = snapshot.get('evidence')
    if (not isinstance(proof, dict) or proof.get('trade_date') != as_of
            or proof.get('close_verified') is not True or proof.get('timezone') != 'Asia/Shanghai'):
        raise ValueError('缺少与目标日一致的上海收盘来源证据')

    def check_timestamp(value):
        try:
            stamp = datetime.fromisoformat(value)
            if stamp.utcoffset() is None:
                raise ValueError
            local = stamp.astimezone(SHANGHAI)
            if local.date().isoformat() != as_of or local.time() < CLOSE_TIME or stamp > now:
                raise ValueError
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError('来源时间未经核实、非当日收盘后或晚于运行时钟') from exc

    articles = _article_sources(snapshot, proof, as_of, check_timestamp)
    if expected_article_urls is not None and (articles is None or set(articles) != set(expected_article_urls)):
        raise ValueError('已核文章与命令明确指定的来源不一致')
    rows = snapshot.get('rows')
    if not isinstance(rows, list) or not rows:
        raise ValueError('来源没有可核对的个股数据，不能报告为空名单')
    if articles is None:  # 采集器只支持两套协议；partial 仅描述覆盖，不是来源豁免。
        _market_coverage(snapshot, proof, rows)
    counts = dict.fromkeys(articles or (), 0)
    for row in rows:
        if not isinstance(row, dict) or row.get('trade_date') != as_of:
            raise ValueError('个股来源行交易日期缺失或不符')
        url = row.get('source_url')
        if articles is None:
            check_timestamp(row.get('quote_time'))
        else:
            article = articles.get(url) if isinstance(url, str) else None
            if article is None or row.get('sector') != article['sector']:
                raise ValueError('个股行找不到同日、同行业对应的收盘文章')
            counts[url] += 1
    for url, count in counts.items():
        declared = articles[url].get('row_count')
        if not count or type(declared) is not int or count != declared:
            raise ValueError('文章来源与实际归属的明细行数不一致')
    if articles is not None:
        totals = {article['sector']: article['sector_net_yuan'] for article in articles.values()}
        claimed = snapshot.get('sector_totals')
        if (not isinstance(claimed, dict) or not all(map(_yuan_value, claimed.values()))
                or len(totals) != len(articles) or totals != claimed):
            raise ValueError('行业原文净额与对应收盘文章不一致')


def _failure(day, following, reason, kind):
    return {'as_of': day, 'next_trade_date': following, 'status': 'insufficient_data',
            'status_note': reason, 'error_kind': kind, 'coverage': 'unknown',
            'candidates': [], 'risk_watch': [], 'sectors': []}


def _evaluate(day, following, input_file, urls, limit, now):
    raw = None
    try:
        if input_file is None:
            snapshot = _fetch(day, urls)
            raw = _json_bytes(snapshot)
        else:
            raw = input_file.read_bytes()
            snapshot = _read_snapshot(raw)
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        kind = 'feed' if input_file is None else 'input'
        return _failure(day, following, f'获取目标日快照失败：{exc}', kind), raw
    try:
        verify_close(snapshot, day, now or datetime.now(SHANGHAI), expected_article_urls=urls)
    except ValueError as exc:
        return _failure(day, following, str(exc), 'evidence'), raw

    from ashare.flow_watch import build_report
    report = build_report(snapshot, as_of=day, next_trade_date=following, limit=limit)
    if report['status'] not in EVALUATED | {'insufficient_data'} or report['as_of'] != day:
        raise ValueError('筛选器返回未知状态或错日结果')
    if report['status'] in EVALUATED and report.get('coverage') not in {'partial', 'full'}:
        return _failure(day, following, '无法确认已评估样本的覆盖范围', 'coverage'), raw
    return report, raw


def _markdown(report) -> bytes:
    if report['status'] in EVALUATED:
        from ashare.flow_watch import render_markdown
        text = render_markdown(report)
    else:
        text = (f"# {report['as_of']} 收盘资金观察：证据不足\n\n{report['status_note']}\n\n"
                '未生成观察名单。这不是“当日无候选”，不要把旧名单当作本次新名单。\n')
    cal = report['calendar']
    source = f"[交易所年度休市公告]({cal['source_url']})"
    next_day = report['next_trade_date'] or '待下一年度交易所公告确认，不按工作日猜测'
    return (text.rstrip() + f'\n\n上海收盘门槛：{CLOSE_TIME:%H:%M}（UTC+08:00）。'
            f'日历依据：{source}；下一交易日：{next_day}。\n').encode('utf-8')


@contextmanager
def _publish_lock(day_dir):
    # 锁定固定文件（不删除）；Windows 和 POSIX 都在进程退出后由内核释放持有的锁。
    with (day_dir / '.publish.lock').open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _write_synced(path, content):
    with path.open('xb') as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def _version(files):
    hashes = {key: hashlib.sha256(value).hexdigest() for key, value in files.items()}
    return hashlib.sha256(_json_bytes(hashes)).hexdigest()


def _descriptor(day, version, report, has_snapshot):
    base = f'versions/{version}/'
    return {'as_of': day, 'version': version, 'status': report['status'], 'coverage': report['coverage'],
            'eligible_rows': report.get('counts', {}).get('eligible_rows', 0),
            'json': base + 'report.json', 'markdown': base + 'report.md',
            'snapshot': base + 'snapshot.json' if has_snapshot else None}


def _current(day_dir):
    path = day_dir / 'current.json'
    try:
        current = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    # 不从不明/损坏的指针拼任意路径，更不把其当成“还没有”而覆盖旧成品。
    version = current.get('version') if isinstance(current, dict) else None
    if not isinstance(version, str) or not re.fullmatch('[0-9a-f]{64}', version):
        raise ValueError('现有成品索引损坏或不属此程序')
    base = day_dir / 'versions' / version
    files = {name: (base / name).read_bytes() for name in ('report.json', 'report.md', 'snapshot.json')}
    if _version(files) != version:
        raise ValueError('现有成品文件摘要不符，停止发布')
    report = json.loads(files['report.json'])
    if (not isinstance(report, dict) or report.get('as_of') != day_dir.name
            or report.get('status') not in EVALUATED or current != _descriptor(day_dir.name, version, report, True)):
        raise ValueError('现有成品与索引不符，停止发布')
    return current


def _source_facts(snapshot):
    # 行与原文不依赖抓取顺序；覆盖备注和多篇报道中的首链接只是展示。核实过的事实一个也不删。
    facts = {k: v for k, v in snapshot.items() if k != 'coverage_note'}
    rows = facts['rows']
    by_code = {r['code']: r for r in rows if isinstance(r, dict) and isinstance(r.get('code'), str)}
    if len(by_code) != len(rows):
        return None
    facts['rows'] = by_code
    evidence = facts['evidence'] = dict(facts['evidence'])
    # 发现过程（主源报错、翻过的页、被排除的候选）每次都可能不同，不是已核事实。
    for key in DISCOVERY_KEYS:
        evidence.pop(key, None)
    if 'articles' in evidence:
        evidence['articles'] = {item['url']: item for item in evidence['articles']}
        facts.pop('source_url', None)  # 已逐篇核验，top URL 只是其中一篇。
    return facts


def _includes(new, old):
    if isinstance(old, dict):
        return isinstance(new, dict) and all(k in new and _includes(new[k], v) for k, v in old.items())
    return type(new) is type(old) and new == old


def _prefer(attempt, previous, day_dir):
    if previous is None or attempt['coverage'] == 'full' and previous['coverage'] != 'full':
        return True
    if attempt['coverage'] != previous['coverage']:
        return False
    def load(descriptor):
        return _read_snapshot((day_dir / descriptor['snapshot']).read_bytes())

    old, new = load(previous), load(attempt)
    if _json_bytes(old) == _json_bytes(new):
        return True  # 同一已核输入换 limit 或规则重算；旧成品仍在不可变版本目录。
    if attempt['coverage'] == 'full':
        return attempt['eligible_rows'] >= previous['eligible_rows']
    # 全行情只缺少数无报价个股时也是 partial，但它是逐只取数的全清单，比文章披露的榜内样本完整；
    # 有效行更多才换，反方向（文章顶替全行情）仍走下方超集规则，不会成立。
    if 'articles' in old['evidence'] and 'articles' not in new['evidence']:
        return attempt['eligible_rows'] > previous['eligible_rows']
    # 同一局部样本可增加原始凭据字段、重算规则；不同局部样本只在旧证据完整保留且有效行增加时升级。
    old_facts, new_facts = _source_facts(old), _source_facts(new)
    if old_facts is None or new_facts is None or not _includes(new_facts, old_facts):
        return False
    return (len(new['rows']) == len(old['rows']) or attempt['eligible_rows'] > previous['eligible_rows'])


def archive(output_dir: Path, report: dict, raw: bytes | None) -> dict:
    day = iso_date(report['as_of']).isoformat()
    day_dir = output_dir.resolve() / day
    versions = day_dir / 'versions'
    versions.mkdir(exist_ok=True, parents=True)
    files = {'report.json': _json_bytes(report), 'report.md': _markdown(report)}
    if raw is not None:
        files['snapshot.json'] = raw
    version = _version(files)
    attempt = _descriptor(day, version, report, raw is not None)
    manifest = day_dir / 'current.json'

    with tempfile.TemporaryDirectory(prefix='.stage-', dir=day_dir) as tmp:
        stage = Path(tmp) / 'edition'
        stage.mkdir()
        for name, data in files.items():
            _write_synced(stage / name, data)
        with _publish_lock(day_dir):
            current = _current(day_dir)
            final = versions / version
            if final.exists():
                if any((final / name).read_bytes() != content for name, content in files.items()):
                    raise ValueError('同一摘要的既有版本损坏，拒绝覆盖')
            else:
                stage.rename(final)  # 同卷，一次提交配套 JSON/Markdown/快照；从不改写版本内文件。
            if attempt['status'] not in EVALUATED:
                publication = 'retained' if current else 'attempt_only'
            elif current == attempt:
                publication = 'unchanged'
            elif _prefer(attempt, current, day_dir):
                pointer = Path(tmp) / 'current.json'
                _write_synced(pointer, _json_bytes(attempt))
                os.replace(pointer, manifest)  # 唯一现行成品切换点；读者不会看到混合版本。
                current, publication = attempt, 'published'
            else:
                publication = 'retained'

    def absolute(descriptor):
        if descriptor is None:
            return None
        return {**descriptor, **{key: str(day_dir / descriptor[key]) if descriptor[key] else None
                                for key in ('json', 'markdown', 'snapshot')}}

    return {'publication': publication, 'attempt': absolute(attempt), 'current': absolute(current),
            'manifest': str(manifest) if current else None}


def _positive(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError('--limit 须为正整数')
    return value


def main(argv=None, *, now: datetime | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--as-of', type=iso_date, metavar='YYYY-MM-DD', help='默认上海当日；不回退到最近开市日')
    parser.add_argument('--output-dir', type=Path, default=DEFAULT_DIR, help='归档目录（默认 data/flow_watch）')
    parser.add_argument('--limit', type=_positive, default=5, help='每种名单最多展示只数（默认 5）')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--input', type=Path, help='重放已核结构化快照（可直接使用归档中的 snapshot.json）')
    source.add_argument('--article-url', action='append', metavar='URL', help='明确使用同日收盘文章；可重复')
    args = parser.parse_args(argv)
    clock = now or datetime.now(SHANGHAI)
    day = args.as_of or clock.astimezone(SHANGHAI).date()
    key = day.isoformat()
    state, reason = close_gate(day, clock)
    close_at = datetime.combine(day, CLOSE_TIME, SHANGHAI).isoformat() if is_trading_day(day) else None
    following = next_trade_date(day)
    next_key = following.isoformat() if following else None
    if state != 'closed':
        result = {'as_of': key, 'status': state, 'status_note': reason, 'publication': 'skipped',
                  'attempt': None, 'current': None, 'manifest': None}
        code = 0 if state in {'non_trading_day', 'not_closed'} else 1
    else:
        try:
            report, raw = _evaluate(key, next_key, args.input, args.article_url, args.limit, now)
            report['calendar'] = {'timezone': 'Asia/Shanghai', 'source_url': NOTICES[day.year].source_url,
                                  'close_at': close_at, 'next_date_known': following is not None}
            report['limit'] = args.limit
            result = {'as_of': key, 'status': report['status'],
                      'status_note': report['status_note'], 'coverage': report['coverage'],
                      'error_kind': report.get('error_kind'), **archive(args.output_dir, report, raw)}
            code = 0 if report['status'] in EVALUATED else 1
        except (OSError, ValueError, KeyError, RuntimeError, TypeError, ImportError) as exc:
            result = {'as_of': key, 'status': 'run_error', 'status_note': f'处理或发布失败：{exc}',
                      'error_kind': 'processing_or_storage', 'publication': 'not_published',
                      'attempt': None, 'current': None, 'manifest': None}
            code = 2
    # ASCII JSON 使 Windows 控制台、重定向、调度进程均能无损解码中文（正文文件统一 UTF-8）。
    result = {'coverage': 'unknown', 'error_kind': None, **result, 'next_trade_date': next_key,
              'close_at': close_at, 'read_note': READ_NOTE[result['publication']]}
    print(json.dumps(result, ensure_ascii=True))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
