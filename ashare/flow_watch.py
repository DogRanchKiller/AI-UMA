"""收盘主力资金观察；纯函数，不读行情、不写账本、不推算交易日。"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from html import escape
from urllib.parse import urlsplit

# 项目股票池中的沪深主板号段；六位码不是跨市场唯一标识，来源须为 A 股源。
_PREFIX = dict.fromkeys(('600', '601', '603', '605'), 'SH') | dict.fromkeys(('000', '001', '002', '003'), 'SZ')
_EXCHANGE = dict.fromkeys(('SH', 'SSE', 'XSHG', '上海', '沪市', '沪A', '上海证券交易所', '1'), 'SH') | dict.fromkeys(
    ('SZ', 'SZSE', 'XSHE', '深圳', '深市', '深A', '深圳证券交易所', '0'), 'SZ')
_MISSING = {'', '-', '--', '—', 'N/A', 'NA', 'NONE', 'NAN', 'NULL', '<NA>', '未知', '未分类', '未披露', '无', '暂无'}
_A_SHARES = {'A', 'A股', '股票', '普通股', '沪A', '深A', 'STOCK', 'EQUITY', 'A_SHARE', 'A股股票'}
_NON_STOCK = ('指数', 'ETF', 'LOF', '基金', '转债', '国债', '优先股', '存托凭证', 'B股')
_SHANGHAI = timezone(timedelta(hours=8))
_NEAR_LIMIT_PCT = 9.8  # 10% 常规幅度的 98%；风险提示线，不是个股的法定涨停价。
_CONFIRM = '次交易日有真实报价后，观察同板块是否延续强势、个股能否站稳前收且同口径主力仍净流入；缺证据即未确认。'
_INVALIDATE = '若资金转为净流出，或个股跌破前收且板块转弱，撤销观察；停牌或无报价时不作成交判断。'


def _iso_day(value):
    if not isinstance(value, str):
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return value if day.isoformat() == value else None


def _text(value):
    if not isinstance(value, str):
        return ''
    text = ' '.join(value.split())
    return '' if text.upper() in _MISSING else text


def _number(value):
    # 输入边界为 JSON；布尔、空值、字符串（尤其是带万/亿单位的）都不是元/百分点。
    if type(value) not in (int, float):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def _url(value):
    if not isinstance(value, str) or not value or re.search(r'[\s<>|\\\x00-\x1f\x7f]', value):
        return ''
    try:
        url = urlsplit(value)
        port = url.port  # urlsplit 只在取 port 时才验证数字和上界。
    except ValueError:
        return ''
    if url.scheme in ('http', 'https') and url.hostname and url.username is None and url.password is None and port != 0:
        return value
    return ''


def _mainboard_identity(row, code, label):
    """判断是否属于该主板证券身份；同码的跨交易所证券、指数等不是这只股票。"""
    exchange = _PREFIX.get(code[:3])
    if not exchange:
        return False
    if 'exchange' in row and _EXCHANGE.get(str(row['exchange']).strip().upper()) != exchange:
        return False
    for field in ('security_type', 'asset_type', 'instrument_type', 'security_kind', 'kind'):
        if field in row and _text(row[field]).upper() not in _A_SHARES:
            return False
    return not (label.startswith(('上证', '沪深300', '中证', '深证成指')) or label.endswith('B') or
                any(marker in label for marker in _NON_STOCK))


def _trade_state(row):
    """不必为没有披露这些可选字段的文章补行情；但不忽略已有的停牌/无成交证据。"""
    true, false = ('true', '1', 'yes', '是'), ('false', '0', 'no', '否')
    status_fields = (
        (('isST', 'is_st'), (*false, '正常'), (*true, 'st', '*st')),
        (('suspended', 'is_suspended', 'halted', 'is_halted'), (*false, '正常'), (*true, '停牌')),
        (('tradestatus', 'trade_status', 'trading_status'), ('1', '正常', '交易', '交易中', '正常交易', 'trading', 'active'),
         ('0', '停牌', '暂停交易', 'halted', 'suspended')),
        (('quote_available',), true, false),
    )
    for fields, active, inactive in status_fields:
        for field in fields:
            if field in row:
                flag = str(row[field]).strip().lower()
                if flag in inactive:
                    return 'excluded'
                if flag not in active:
                    return 'invalid'
    for field in ('price', 'close', 'last_price', 'latest_price', 'volume', 'vol', 'amount', 'amount_yuan', 'turnover_yuan'):
        if field in row:
            value = _number(row[field])
            if value is None or value < 0:
                return 'invalid'
            if value == 0:
                return 'excluded'
    return 'eligible'


def _same_day(row, as_of):
    if any(row[key] != as_of for key in ('trade_date', 'as_of', 'date') if key in row):
        return False
    if 'quote_time' in row:
        try:
            stamp = datetime.fromisoformat(row['quote_time'])
            if stamp.tzinfo is None:
                return False
            local = stamp.astimezone(_SHANGHAI)
            return local.date().isoformat() == as_of and local.hour >= 15
        except (ValueError, TypeError, OverflowError):
            return False
    return True


def _checked_row(row, as_of, source_url):
    """返回（分类、可识别的主板股票代码、合格明细）；风险或停牌不改变股票身份。"""
    if not isinstance(row, dict):
        return 'invalid', None, None
    code, name = row.get('code'), _text(row.get('name'))
    if not isinstance(code, str) or not re.fullmatch(r'[0-9]{6}', code):
        return 'invalid', None, None
    label = unicodedata.normalize('NFKC', name).replace(' ', '').upper()
    if not _mainboard_identity(row, code, label):
        return 'excluded', None, None
    if not name or not _same_day(row, as_of):
        return 'invalid', code, None
    if label.startswith(('N', 'C')) or any(marker in label for marker in ('ST', '退', '停牌')):
        return 'excluded', code, None
    state = _trade_state(row)
    if state != 'eligible':
        return state, code, None
    sector, net, pct = _text(row.get('sector')), _number(row.get('net_yuan')), _number(row.get('pct_change'))
    url = source_url if row.get('source_url') is None else _url(row['source_url'])
    if not sector or net is None or pct is None or pct <= -100 or not url:
        return 'invalid', code, None
    return 'eligible', code, dict(code=code, name=name, sector=sector, net_yuan=net, pct_change=pct, source_url=url)


def _collect(rows, as_of, source_url, counts):
    by_code = defaultdict(list)
    for raw in rows:
        state, code, row = _checked_row(raw, as_of, source_url)
        if code is None:
            counts[state + '_rows'] += 1
        else:
            by_code[code].append((state, row))

    ranked = []
    for records in by_code.values():
        if len(records) > 1:
            # 同一主板证券的所有重复行一起隔离，包括与停牌、ST 或缺数记录相矛盾的合格行。
            counts['invalid_rows'] += len(records)
            continue
        state, row = records[0]
        counts[state + '_rows'] += 1
        if row is not None:
            ranked.append(row)
    return sorted(ranked, key=lambda row: (-row['net_yuan'], -row['pct_change'], row['code']))


def _summaries(rows, totals):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row['sector']].append(row['net_yuan'])
    result = []
    for sector, values in grouped.items():
        result.append(dict(sector=sector, sample_net_yuan=math.fsum(values), sample_count=len(values),
                           source_all_board_net_yuan=_number(totals.get(sector))))
    return sorted(result, key=lambda s: (-s['sample_net_yuan'], s['sector']))


def _money(value):
    for scale, unit in ((100_000_000, '亿元'), (10_000, '万元')):
        if abs(value) >= scale:
            return f'{value / scale:+,.2f}{unit}'
    return f'{value:+,.2f}元' if value else '0.00元'


def _matches_evidence(snapshot, as_of):
    if 'evidence' not in snapshot:
        return True  # 简明快照只声明 as_of；强证据校验在日历/采集入口。
    evidence = snapshot['evidence']
    return (isinstance(evidence, dict) and evidence.get('trade_date') == as_of and
            evidence.get('close_verified') is True and evidence.get('timezone') == 'Asia/Shanghai')


def build_report(snapshot: dict, *, as_of: str, next_trade_date: str | None, limit: int = 5) -> dict:
    """坏快照返回 insufficient_data；错误的调用参数抛 ValueError。日期由上游交易日历提供。"""
    if not _iso_day(as_of) or (next_trade_date is not None and
                               (not _iso_day(next_trade_date) or next_trade_date <= as_of)):
        raise ValueError('as_of/next_trade_date 必须是 YYYY-MM-DD，已知次交易日须晚于观察日')
    if type(limit) is not int or limit <= 0:
        raise ValueError('limit 必须为正整数')

    counts = dict(input_rows=0, eligible_rows=0, invalid_rows=0, excluded_rows=0)
    report = dict(as_of=as_of, next_trade_date=next_trade_date, status='insufficient_data',
                  status_note='缺少可核验的收盘快照。', source='', source_url='', coverage='unknown',
                  coverage_note='', counts=counts, limit=limit, sectors=[], candidates=[], risk_watch=[],
                  confirmation=_CONFIRM, invalidation=_INVALIDATE)
    if not isinstance(snapshot, dict):
        return report
    source, source_url = _text(snapshot.get('source')), _url(snapshot.get('source_url'))
    report.update(source=source, source_url=source_url)
    if snapshot.get('as_of') != as_of:
        stamp = _iso_day(snapshot.get('as_of')) or '无法核实'
        report['status_note'] = f'快照日期为 {stamp}，未能核实目标日 {as_of}；不沿用其他日期。'
        return report
    if not _matches_evidence(snapshot, as_of):
        report['status_note'] = '随附的收盘证据与目标交易日、收盘状态或时区不符。'
        return report
    coverage, note = snapshot.get('coverage'), _text(snapshot.get('coverage_note'))
    if (not source or not source_url or coverage not in ('partial', 'full') or
            not isinstance(snapshot.get('coverage_note'), str)):
        report['status_note'] = '来源、来源网址或覆盖范围信息不完整。'
        return report
    report.update(coverage=coverage, coverage_note=note)
    rows = snapshot.get('rows')
    if not isinstance(rows, list) or not rows:
        report['status_note'] = '来源未提供可核验的个股明细，不能判定为无候选。'
        return report

    counts['input_rows'] = len(rows)
    ranked = _collect(rows, as_of, source_url, counts)
    if counts['invalid_rows']:
        report['coverage'] = 'partial'
        report['coverage_note'] = f'{note} 有 {counts["invalid_rows"]} 条明细无效或重复，仅按有效披露样本报告。'.strip()
    if not ranked:
        report['status_note'] = '过滤后没有可评估的沪深主板个股明细，不能据此宣称没有机会。'
        return report
    totals = snapshot.get('sector_totals', {})
    try:
        report['sectors'] = _summaries(ranked, totals if isinstance(totals, dict) else {})
    except OverflowError:
        report['status_note'] = '板块样本汇总超出有限金额范围，无法可靠排名。'
        return report

    for rank, row in enumerate(ranked, 1):
        net, pct = row['net_yuan'], row['pct_change']
        if net <= 0 or pct <= 0:
            continue
        risk = pct >= _NEAR_LIMIT_PCT
        target = report['risk_watch' if risk else 'candidates']
        if len(target) < limit:
            reason = f'主力净流入{_money(net)}，在有效主板样本中净额排第 {rank}，当日收涨 {pct:g}%。'
            if risk:
                reason += f'已达 {_NEAR_LIMIT_PCT:g}% 风险线，不能据此确认封板。'
            else:
                reason += '资金和价格同向，未达常规涨停附近的风险线。'
            target.append(dict(row, reason=reason))
    if report['candidates']:
        report.update(status='ok', status_note='有正净流入且收涨的普通观察股；不凑足名额。')
    else:
        report.update(status='no_candidates', status_note='在本次可评估范围内无普通观察股。' +
                      ('接近常规涨停者仅列风险观察。' if report['risk_watch'] else '不以流出、平盘或下跌股票补位。'))
    return report


def _md(text):
    # 来源文字不是 Markdown 模板；防止备注/名称拆表、嵌入链接或 HTML。
    return re.sub(r'([\\`*_\[\]|])', r'\\\1', escape(str(text), quote=False))


def render_markdown(report: dict) -> str:
    """将 build_report 的字典渲染成面向次日复核的收盘报告。"""
    status = {'ok': '有观察候选', 'no_candidates': '无普通候选', 'insufficient_data': '数据不足'}[report['status']]
    coverage = {'full': '来源全量明细，以下统计仅限过滤后主板样本',
                'partial': '披露样本（非全市场或全行业排名）', 'unknown': '范围未知'}[report['coverage']]
    link = f' <{report["source_url"]}>' if report['source_url'] else ''
    counts = report['counts']
    lines = [f'# {report["as_of"]} 收盘资金与板块观察', '',
             f'- 次交易日：{report["next_trade_date"] or "待交易日历确认"}',
             f'- 运行状态：{status}（`{report["status"]}`）。{report["status_note"]}',
             f'- 来源：{_md(report["source"] or "未确认")}{link}',
             f'- 范围：{coverage}。{_md(report["coverage_note"])}',
             '- 仅沪深主板 A 股，排除创业板、科创板、北交所及 ST、退市、N/C 等风险标记和无有效行情标的。'
             f'收到 {counts["input_rows"]} 条；可评估 {counts["eligible_rows"]} 只，范围外或无交易 {counts["excluded_rows"]} 条，'
             f'无效或重复 {counts["invalid_rows"]} 条。']
    if report['status'] != 'insufficient_data':
        lines += ['', '## 板块资金',
                  f'按过滤后行业样本净额排序，列前 {min(len(report["sectors"]), report["limit"])} 个。'
                  '样本合计包含合格明细的流入和流出，不是入选个股小计，也不是来源全行业总额。', '',
                  '| 所属板块 | 有效主板样本 | 样本主力净额 | 来源独立全行业净额¹ |', '|---|---:|---:|---:|']
        for sector in report['sectors'][:report['limit']]:
            source_net = sector['source_all_board_net_yuan']
            lines.append(f'| {_md(sector["sector"])} | {sector["sample_count"]} 只 | {_money(sector["sample_net_yuan"])} '
                         f'| {_money(source_net) if source_net is not None else "未提供"} |')
        lines += ['', '¹ 来源全行业含其他上市板，不是沪深主板口径，不参与个股排名。未提供不等于零。']
        for key, heading in (('candidates', '普通观察股'), ('risk_watch', '涨幅偏高：风险观察')):
            lines += ['', f'## {heading}']
            if not report[key]:
                lines.append('无。')
                continue
            lines += ['', '| 代码 | 名称 | 所属板块 | 当日主力净流入 | 当日涨跌幅 | 观察理由 |', '|---|---|---|---:|---:|---|']
            for row in report[key]:
                lines.append(f'| {row["code"]} | [{_md(row["name"])}](<{row["source_url"]}>) | {_md(row["sector"])} '
                             f'| {_money(row["net_yuan"])} | {row["pct_change"]:+g}% | {_md(row["reason"])} |')
    lines += ['', '## 次交易日复核', f'- 确认：{report["confirmation"]}', f'- 失效：{report["invalidation"]}',
              f'- 当日涨幅 ≥ {_NEAR_LIMIT_PCT:g}% 仅作风险观察，不是封板证据。资金为来源统计的有符号主力净额，'
              '不是成交额；金额按单位显示到两位小数。观察名单不是上涨概率、收益承诺或成交指令。']
    return '\n'.join(lines) + '\n'
