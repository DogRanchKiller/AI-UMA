"""本机腾讯分钟报价快照。每次只采当前计划点，收盘离线核对，不构造分钟 K 线。"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import re
import sys
import time
from email.utils import parsedate_to_datetime
from hashlib import sha256
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

from . import bars, board, exchange_calendar, link_router, minute_review, paths, quote_followup, radar, report, sources, user_picks
from .daily import _write_text

BJ = timezone(timedelta(hours=8))
SLOTS = tuple(f'{m // 60:02d}:{m % 60:02d}' for start in (570, 780) for m in range(start, start + 121))
BATCH = 60
SAMPLE_SECOND = 18
ROTATION_SECOND = 28


def _now():
    return datetime.now(BJ)


def _error(at, message):
    path = paths.DATA / 'minute' / 'error.log'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as f:
        f.write(f'[{at:%Y-%m-%d %H:%M:%S}] {message}\n')


def _calendar_open(scheduled):
    """漏跑竞价时才查交易日历；确认休市当日不再查，日历断线十分钟后再试。"""
    day = str(scheduled.date())
    path = paths.DATA / 'minute' / 'calendar.json'
    if path.is_file():
        saved = json.loads(path.read_text(encoding='utf-8'))
        if saved['day'] == day:
            if saved['open'] is not None:
                return saved['open']
            if scheduled < datetime.fromisoformat(saved['retry_at']):
                return False
    status = None
    try:
        with bars.bs_session() as bs:
            rs = bs.query_trade_dates(start_date=day, end_date=day)
            if rs.error_code != '0' or not rs.next():
                raise ValueError('未返回当天日历')
            row = rs.get_row_data()
            if row not in ([day, '0'], [day, '1']):
                raise ValueError('日期或开市标记无效')
            status = row[1] == '1'
    except (OSError, ValueError) as exc:
        _error(scheduled, f'开市待确认，BaoStock 日历不可用：{exc}')
    saved = dict(day=day, open=status, retry_at=(scheduled + timedelta(minutes=10)).isoformat())
    _write_text(json.dumps(saved), path)
    return status is True


def _browser_watch(root, scheduled):
    """只在首采前收盘中页下载的代码数组。保留最近一版，清空后不回退到旧下载。"""
    saved = root / 'browser-watch.json'
    current = {'version': 0, 'codes': []}
    if saved.is_file():
        current = json.loads(saved.read_text(encoding='utf-8'))
    inbox = user_picks._downloads()
    if inbox:
        for path in sorted(inbox.glob('ashare-watch-*.json'), reverse=True):
            match = re.fullmatch(r'ashare-watch-([0-9]{13})(?: ?\(\d+\))?\.json', path.name)
            if not match:
                continue
            version = int(match[1])
            if version <= current['version']:
                break
            if version >= (scheduled + timedelta(minutes=1)).timestamp() * 1000:
                continue
            try:
                codes = json.loads(path.read_text(encoding='utf-8-sig'))
                if not isinstance(codes, list) or not all(
                        isinstance(c, str) and c.isascii() and board.is_main(c) for c in codes):
                    raise ValueError
            except (OSError, ValueError):
                _error(scheduled, f'{path.name} 无法读取或不是主板代码清单，跳过')
                continue
            current = {'version': version, 'codes': sorted(set(codes))}
            _write_text(json.dumps(current), saved)
            break
    return current


def _plan(day, *, scheduled=None):
    """优先认当天竞价或午间存档，日终离线回查只认当时已有的名单。"""
    closing = scheduled is None
    folder = paths.DATA / 'minute' / str(day)
    target = folder / 'plan.json'
    if target.is_file():
        return json.loads(target.read_text(encoding='utf-8'))
    directory = paths.day_dir(day)
    auction = directory / 'auction_picks.csv'
    evidence = next((directory / name for name in ('auction.csv', 'midday.csv', 'auction_picks.csv')
                     if (directory / name).is_file()), None)
    if closing and not evidence and not (directory / 'market.csv').is_file():
        return None
    names = {}
    if evidence:
        with evidence.open(encoding='utf-8-sig', newline='') as f:
            names = {r['code']: r['name'] for r in csv.DictReader(f) if board.is_main(r.get('code') or '')}
        if not names and not closing:
            return None

    source = '当天竞价对照'
    picks = auction
    if not auction.is_file():
        source = ''
        if exchange_calendar.is_session(day) and (prev := link_router.previous(str(day))):
            prior = paths.day_dir(prev)
            picks = prior / 'picks.csv'
            marker = prior / 'published.txt'
            if picks.is_file() and marker.is_file() and marker.read_text(encoding='utf-8').strip() == '已发布':
                source = f'{prev} 四榜'
    codes = set()
    if source:
        with picks.open(encoding='utf-8-sig', newline='') as f:
            for row in csv.DictReader(f):
                code = row['code']
                if (row['list'] in report.AUCTION_LISTS and board.is_main(code)
                        and board.tradable_name(names.get(code, row['name']) or '')):
                    codes.add(code)
    watch = folder.parent / 'watch.txt'
    extra = set()
    # 日终不能用后来改过的关注文件倒推早上的计划。
    if not closing and watch.is_file():
        for line in watch.read_text(encoding='utf-8-sig').splitlines():
            code = line.strip().lower()
            if code.isascii() and board.is_main(code) and (code not in names or board.tradable_name(names[code] or '')):
                extra.add(code)
    if not closing:
        browser = _browser_watch(folder.parent, scheduled)
        tracked = [c for c in browser['codes'] if c not in names or board.tradable_name(names[c] or '')]
        extra.update(tracked)
        if paths.private_jobs():
            from . import decision_sim
            extra.update(c for c in decision_sim.watch(day) if c not in names or board.tradable_name(names[c] or ''))
            if (paths.HOME/'unified_enabled').is_file() and paths.enabled('research_jobs'):
                from . import session_review
                review = session_review.latest(paths.DATA,scheduled)
                extra.update(c for c in review.get('focus',[]) if board.is_main(c)
                             and (c not in names or board.tradable_name(names[c] or '')))
            research = paths.DATA / 'ai_million' / 'research' / f'{day}.json'
            if (paths.HOME/'million_writer_enabled').is_file() and research.is_file():
                sealed = json.loads(research.read_bytes())
                if sealed['status'] == '已有预案' and sealed['target'] == str(day) and sealed.get('model')!='隔离验证':
                    extra.update(r['code'] for r in sealed['reports'])
    plan = dict(day=str(day), source=source, codes=sorted(extra) + sorted(codes - extra), extra=len(extra - codes),
                reconstructed=closing)
    if not closing:
        if (not plan['codes'] and not (paths.private_jobs() and radar.universe())) or (not evidence and not _calendar_open(scheduled)):
            return None
        if browser['version']:
            plan['browser'] = tracked
            plan['browser_version'] = browser['version']
        plan['confirmed_by'] = evidence.name if evidence else 'BaoStock 交易日历'
        if paths.research_jobs():
            try:
                from . import scout_minute
                scout_minute.include(plan, names, BATCH)
            except Exception as exc:
                _error(scheduled, f'独立候选名单待核：{type(exc).__name__}')
        _write_text(json.dumps(plan, ensure_ascii=False), target)
    return plan


def _quote(code, lines, received, scheduled):
    issues = []
    row = dict(collected_at=received.isoformat(timespec='seconds'), issues=issues)
    if not lines:
        issues.append('缺报价')
        return row
    if len(lines) != 1:
        issues.append('回包重码')
        row['reply_count'] = len(lines)
        row['stamps'] = [v[30] for v in lines if len(v) > 30 and v[30].isdigit()]
        return row
    v = lines[0]
    if len(v) < 50 or v[2] != code[2:]:
        issues.append('截断或错码')
        return row
    if not board.tradable_name(v[1]):
        issues.append('名称不适用')
        return row
    stamp = v[30]
    if len(stamp) == 14 and stamp.isascii() and stamp.isdigit():
        row['quote_at'] = stamp
        try:
            quoted = datetime.strptime(stamp, '%Y%m%d%H%M%S').replace(tzinfo=BJ)
        except ValueError:
            issues.append('时间无效')
        else:
            if quoted > received:
                issues.append('未来报价')
            elif quoted < scheduled:
                issues.append('过期报价')
    else:
        issues.append('时间无效')
    if received.replace(second=0, microsecond=0) != scheduled:
        issues.append('跨分钟回包')
    # 腾讯停牌行也会更新当天时间并带回昨收，不能算作有效成交。
    if v[40] == 'S':
        issues.append('停牌')
        return row
    # 35 的第三项是元；37 是舍入过的万元。
    amounts = v[35].split('/')
    try:
        numbers = [float(x) for x in (v[3], v[6], amounts[2] if len(amounts) == 3 else '')]
        if not all(math.isfinite(x) and x > 0 for x in numbers):
            raise ValueError
        row['price'], row['volume'], row['amount'] = numbers
    except ValueError:
        issues.append('价量额无效')
    # 盘口缺值不影响报价核对，也不能把缺失的卖单当作零。
    row['name'] = board.clean_name(v[1])
    row['suspended'] = False
    for key, i in (('preclose', 4), ('bid', 9), ('bid_volume', 10), ('ask', 19), ('ask_volume', 20),
                   ('limit_up', 47), ('limit_down', 48), ('low', 34)):
        try:
            value = float(v[i])
        except ValueError:
            continue
        if math.isfinite(value) and value >= 0 and (key != 'low' or 0 < value <= row.get('price', 0)):
            row[key] = value
    return row


def capture(*, clock=None):
    """一档一个原子文件；文件内以代码为键。重启和同分钟补跑复用首次结果，包括失败。"""
    clock = clock or _now
    scheduled = clock().astimezone(BJ).replace(second=0, microsecond=0)
    day, hm = scheduled.date(), scheduled.strftime('%H:%M')
    if hm not in SLOTS or exchange_calendar.is_session(day) is False:
        return '跳过：非采集时段'
    if day.year not in exchange_calendar.HOLIDAYS:
        return '跳过：' + exchange_calendar.coverage_warning(day)
    target = paths.DATA / 'minute' / str(day) / 'slots' / f'{scheduled:%H%M}.json'
    if target.is_file():
        return f'{day} {hm} 已留档'
    plan = _plan(day, scheduled=scheduled)
    if not plan:
        return f'跳过：{day} 本机未确认开市或没有可采代码'
    codes = plan['codes']
    folder = target.parent.parent
    i = SLOTS.index(hm)
    scanning = paths.private_jobs() and (paths.DATA / 'info.csv').is_file()
    base, items = None, []
    additions = {'fixed': [], 'rotation': []}
    # 只提前读已有的冻结分组。首档建基准仍放在固定名单留档之后。
    if scanning and (folder/'radar-base.json').is_file() and (folder/'radar.json').is_file():
        try:
            previous = SLOTS[i-1] if hm not in ('09:30', '13:00') else None
            through, due = quote_followup.targets(folder, codes, minute=hm, previous=previous)
            if due:
                base = radar.prepare(folder, codes, i, BATCH)
                if base['day'] == str(day):
                    items, additions = quote_followup.schedule(folder, due, codes, base, SLOTS, i, BATCH)
        except Exception as exc:
            _error(scheduled, f'延迟采样名单未生成：{type(exc).__name__} {exc}')
    rows = _collect(codes + additions['fixed'], scheduled, clock)
    quotes = {c: rows.pop(c) for c in additions['fixed'] if c in rows}
    slot = dict(day=str(day), minute=hm, source='腾讯', rows=rows)
    _write_text(json.dumps(slot, ensure_ascii=False, allow_nan=False, separators=(',', ':')), target)
    if scanning:
        try:
            added = set(plan.get('scout', {}).get('added', []))
            first = added and not (folder/'radar-base.json').exists()
            base = base or radar.prepare(folder, codes, i, BATCH)
            if base and base['day'] == str(day):
                if first and added.intersection(base['names']):
                    # 保留原轮巡时序。直接重新分组可能挤掉尾组，使原来只需一批的档位变成两批。
                    original = sorted(base['names'].keys() - (set(codes) - added))
                    size = 2 * BATCH
                    base['groups'] = [[c for c in original[j:j+size] if c not in added]
                                      for j in range(0, len(original), size)]
                    radar._save(base, folder/'radar-base.json')
                if hm >= '13:00':
                    radar.noon(folder, clock)
                extra = _collect(radar.rotation(base, i) + additions['rotation'], scheduled, clock, rotating=True)
                quotes.update({c: extra.pop(c) for c in additions['rotation'] if c in extra})
                radar._save(dict(day=str(day), minute=hm, source='腾讯', rows=extra), folder/'radar'/target.name)
                if items:
                    try:
                        quote_followup.save(folder, hm, through, items, quotes | extra)
                    except Exception as exc:
                        _error(scheduled, f'延迟报价未留档：{type(exc).__name__} {exc}')
                radar.update(folder, plan, base, SLOTS[:i+1])
                if hm == '15:00':
                    try:
                        radar._save(quote_followup.replay(folder), folder/'quote-followup.json')
                    except Exception as exc:
                        _error(scheduled, f'延迟报价汇总未生成：{type(exc).__name__} {exc}')
        except Exception as exc:
            _error(scheduled, f'主板轮巡或回放失败：{type(exc).__name__} {exc}')
        if scheduled.minute % 15 == 0 and not paths.core_only():
            try:
                from . import trend_research
                trend_research.intraday(day)
            except Exception as exc:
                _error(scheduled, f'趋势盘中核对未更新：{type(exc).__name__} {exc}')
    if paths.research_jobs():
        try:
            from . import scout_minute
            scout_minute.publish(plan, scheduled)
        except Exception as exc:
            _error(scheduled, f'分钟市场资格未更新：{type(exc).__name__}')
    return f'{day} {hm} 已采集 {len(rows)}/{len(codes)} 只（含异常）'


def _clock_record(start, end, server_date, batch):
    # HTTP Date 只精确到整秒，偏差范围包含请求往返与一秒量化，不据此改行情时刻。
    offset = None
    if server_date:
        try:
            server = parsedate_to_datetime(server_date)
            offset = [(server-end).total_seconds(), (server-start).total_seconds()+1]
        except (TypeError, ValueError, OverflowError):
            pass
    return dict(start=start.isoformat(), end=end.isoformat(), server_date=server_date,
                offset_seconds=offset, codes=batch)


def _collect(codes, scheduled, clock, *, rotating=False):
    rows = {}
    # 整分时腾讯还会返回上一分钟的报价。轮巡股更新更慢，按绝对秒数错开，迟启动不再等。
    if codes and clock is _now:
        second = ROTATION_SECOND if rotating else SAMPLE_SECOND
        delay = (scheduled.replace(second=second) - clock()).total_seconds()
        if delay > 0:
            time.sleep(delay)
    clocks = []
    hm = scheduled.strftime('%H:%M')
    for start in range(0, len(codes), BATCH):
        now = clock().astimezone(BJ)
        if now.replace(second=0, microsecond=0) != scheduled or (rotating and now.second >= 42):
            break
        batch = codes[start:start + BATCH]
        try:
            lines = sources.qq_lines(batch)
        except (OSError, ValueError) as exc:
            received = clock().astimezone(BJ)
            clocks.append(_clock_record(now, received, None, batch))
            reason = '断连' if isinstance(exc, OSError) else '回包无效'
            _error(received, f'capture {hm} 腾讯第 {start // BATCH + 1} 批 {len(batch)} 只{reason}：'
                             f'{type(exc).__name__} {exc}')
            for code in batch:
                rows[code] = dict(collected_at=received.isoformat(timespec='seconds'), issues=[reason],
                                  error=type(exc).__name__)
            if rotating:
                break
            continue
        received = clock().astimezone(BJ)
        clocks.append(_clock_record(now, received, getattr(lines, 'server_date', None), batch))
        groups = defaultdict(list)
        for code, fields in lines:
            groups[code].append(fields)
        for code in batch:
            rows[code] = _quote(code, groups[code], received, scheduled)
    if clocks:
        channel = 'radar' if rotating else 'slots'
        folder = paths.DATA / 'minute' / str(scheduled.date()) / 'clocks' / channel
        raw = json.dumps(clocks, ensure_ascii=False, sort_keys=True)
        _write_text(raw, folder/f'{scheduled:%H%M}-{sha256(raw.encode()).hexdigest()}.json')
    return rows


def _closes(day):
    path = paths.day_dir(day) / 'market.csv'
    if not path.is_file():
        return {}, '本地收盘快照未到'
    frame = sources.saved_table(path, require_date=True)
    if frame is None or frame.empty or 'close' not in frame:
        return {}, '本地收盘快照不可用，检查日期、重码和收盘价列'
    closes = {}
    for row in frame.itertuples():
        name = getattr(row, 'name', None)
        if not isinstance(name, str) or not board.tradable_name(name):
            continue
        values = {}
        for field in ('close', 'volume', 'amount'):
            try:
                value = float(getattr(row, field, None))
            except (TypeError, ValueError):
                continue
            if math.isfinite(value) and value > 0:
                values[field] = value
        if 'close' in values:
            closes[row.code] = values
    return closes, '' if closes else '本地快照没有有效收盘价'


def _slot(folder, hm, *, evidence=None):
    path = folder / 'slots' / (hm.replace(':', '') + '.json')
    if not path.is_file():
        return {}, '缺档'
    try:
        raw = path.read_bytes()
        slot = json.loads(raw)
        if (isinstance(slot, dict) and slot.get('day') == folder.name and slot.get('minute') == hm
                and isinstance(slot.get('rows'), dict)):
            if evidence is not None:
                if slot.get('source') != '腾讯':
                    return {}, '报价来源待核'
                evidence.update(source=slot['source'], revision=sha256(raw).hexdigest())
            return slot['rows'], ''
    except ValueError:
        pass
    return {}, '档案损坏'


def _compare(row, last, hm, previous_valid):
    """累计量额可与日内上笔有效值比方向，增量只在同一时段相邻两档都有效时给。"""
    issues = row['issues']
    stamp = row.get('quote_at')
    if last and stamp:
        if stamp == last['quote_at']:
            issues.append('重复报价')
        elif stamp < last['quote_at'] and stamp[:8] == last['quote_at'][:8]:
            issues.append('报价时间倒退')
    if issues:
        return
    if last and row['volume'] < last['volume']:
        issues.append('累计量倒退')
    if last and row['amount'] < last['amount']:
        issues.append('累计额倒退')
    if issues:
        return
    if hm in ('09:30', '13:00'):
        row['interval_issue'] = '时段首档'
        return
    if hm >= '14:57':
        row['interval_issue'] = '收盘集合竞价' if hm < '15:00' else '收盘快照'
        return
    if not previous_valid:
        row['interval_issue'] = '前档无有效报价'
        return
    # 沿用盘中页盘口的 90 秒上限；相邻计划点也可能一次很早、一次很晚。
    quote_gap = datetime.strptime(stamp, '%Y%m%d%H%M%S') - datetime.strptime(last['quote_at'], '%Y%m%d%H%M%S')
    collect_gap = datetime.fromisoformat(row['collected_at']) - datetime.fromisoformat(last['collected_at'])
    if max(quote_gap, collect_gap) > timedelta(seconds=90):
        row['interval_issue'] = '间隔过长'
        return
    row['seconds'] = quote_gap.seconds
    row['delta_volume'] = row['volume'] - last['volume']
    row['delta_amount'] = round(row['amount'] - last['amount'], 2)


def _replay(folder, codes, closes, changes):
    summary = {code: dict(valid=0, last_minute=None, last_price=None, longest_gap=0,
                          max_delay_seconds=None, stale=0) for code in codes}
    gaps = Counter()
    last, counts, missing = {}, Counter(), []
    detail = io.StringIO(newline='')
    writer = csv.writer(detail, lineterminator='\n')
    fields = ('quote_at', 'collected_at', 'price', 'volume', 'amount', 'delta_volume', 'delta_amount',
              'interval_issue', 'error', 'seconds', 'preclose', 'limit_up', 'ask', 'ask_volume')
    writer.writerow(('day', 'code', 'minute', *fields, 'reply_count', 'duplicate_stamps', 'issues'))
    for i, hm in enumerate(SLOTS):
        rows, problem = _slot(folder, hm)
        if problem:
            missing.append(hm)
        for code, item in summary.items():
            row = rows.get(code, {'issues': [problem or '缺档']})
            _compare(row, last.get(code), hm, i > 0 and item['last_minute'] == SLOTS[i - 1])
            changes.observe(code, hm, row)
            if hm == '15:00' and row['issues'] == ['停牌'] and not item['valid']:
                item['suspended'] = True
            if hm == '13:00':
                gaps[code] = 0
            if row['issues']:
                gaps[code] += 1
                item['longest_gap'] = max(item['longest_gap'], gaps[code])
                item['stale'] += '过期报价' in row['issues']
            else:
                gaps[code] = 0
                # 有效报价与收到时刻已核实在同一分钟，延迟取秒差。
                delay = datetime.fromisoformat(row['collected_at']).second - int(row['quote_at'][-2:])
                item['max_delay_seconds'] = max(item['max_delay_seconds'] or 0, delay)
                item['valid'] += 1
                item.update(last_minute=hm, last_price=row['price'], last_volume=row['volume'], last_amount=row['amount'])
                last[code] = row
            counts.update(row['issues'])
            if row.get('interval_issue') == '间隔过长':
                counts[row['interval_issue']] += 1
            writer.writerow((folder.name, code, hm, *(row.get(k) for k in fields), row.get('reply_count'),
                             '、'.join(row.get('stamps', [])), '、'.join(row['issues'])))
    _write_text('\ufeff' + detail.getvalue(), folder / 'detail.csv')
    for code, item in summary.items():
        item.update(coverage=item['valid'] / len(SLOTS), comparable=changes.by_code[code],
                    states=changes.states(code))
        market = closes.get(code, {})
        for key, sampled in (('close', 'last_price'), ('volume', 'last_volume'), ('amount', 'last_amount')):
            value = market.get(key)
            item[key] = value
            item[key + '_diff'] = (round(item[sampled] - value, 2)
                                   if item['last_minute'] == '15:00' and value is not None else None)
    return summary, counts, missing


def _report(result):
    stocks = result['stocks']
    n = len(stocks)
    plan = result['plan']
    source = plan['source'] or '无四榜对照'
    lines = [f"# {result['day']} 分钟报价核对", '', '[盘中变化与近 20 日跟踪](盘中变化.md)', '']
    if n:
        lines += [f"有效 {result['valid']:,} / {result['expected']:,} 个报价点（{result['coverage']:.2%}），"
                  f"{n} 只，整档缺失或损坏 {len(result['missing_slots'])} / {len(SLOTS)}。",
                  f"15:00 有效 {result['end_valid']} 只。"]
        for label, prefix in (('收盘价', ''), ('累计成交量', 'volume_'), ('累计成交额', 'amount_')):
            count = result[prefix + 'compared']
            lines.append(f"{label}可核 {count} 只，差异 {result[prefix + 'different']} 只。" if count else f'{label}待核。')
        if result['missing_slots']:
            lines.append('缺失或损坏时刻：' + '、'.join(result['missing_slots'][:10])
                         + (' 等。' if len(result['missing_slots']) > 10 else '。'))
    else:
        lines.append('当日没有可确认的采集名单，覆盖率和末价偏差待核。')
    if result['market_issue']:
        lines.append(result['market_issue'] + '。')
    if plan['reconstructed']:
        lines.append('未找到盘中计划。日终仅按本地四榜回查，未倒算临时关注。')
    if 'browser' in plan:
        sent = datetime.fromtimestamp(plan['browser_version'] / 1000, BJ)
        codes = plan['browser']
        lines.append(f"浏览器交接（{sent:%m-%d %H:%M}）：本次纳入 {len(codes)} 只（含与四榜重合的股票）"
                     + ('：' + '、'.join(codes) if codes else '') + '。')
    issues = '、'.join(f'{key} {value:,}' for key, value in result['issues'].items())
    lines += ['', f"范围：{source}，另加本机关注 {plan['extra']} 只。",
              f"异常（按报价点，可重叠）：{issues or ('无' if n else '待核')}。",
              '北京时间 09:30 至 11:30、13:00 至 15:00，含首尾。腾讯定时快照，非连续分钟 K 线。',
              '偏差为 15:00 有效报价减去当日本地不复权快照，较早的末笔不替代收盘。',
              '盘后快照可能包含 15:05 至 15:30 的固定价格交易，量额差异不一定是漏采。', '']
    if stocks:
        lines += ['## 逐股盯盘', '', '最长缺档按上午、下午分别计数，含无效报价。延迟取有效报价到本机收到的最大秒差。',
                  '未触发只指有依据的区间。缺档、午休前后不连算，回封需先看到炸板。', '',
                  '| 股票 | 有效档数 | 覆盖率 | 最长缺档 | 最大延迟 | 过期档数 | 已触发 | 未触发 | 数据不足 |',
                  '|---|---:|---:|---:|---:|---:|---|---|---|']
        browser = set(plan.get('browser', []))
        for code in sorted(stocks, key=lambda c: c not in browser):
            x = stocks[code]
            label = ('自选 ' if code in browser else '') + code + ('（停牌）' if x.get('suspended') else '')
            delay = '—' if x['max_delay_seconds'] is None else f"{x['max_delay_seconds']} 秒"
            groups = ['、'.join(k for k, v in x['states'].items() if v == state) or '—'
                      for state in ('已触发', '未触发', '数据不足')]
            lines.append(f"| {label} | {x['valid']}/{len(SLOTS)} | {x['coverage']:.1%} | {x['longest_gap']} | "
                         f"{delay} | {x['stale']} | " + ' | '.join(groups) + ' |')
        lines.append('')
    different = [(code, x) for code, x in stocks.items() if x['close_diff'] or x['volume_diff'] or x['amount_diff']]
    if different:
        lines.extend(['| 代码 | 15:00 报价 | 收盘价 | 价差（元） | 量差（手） | 额差（元） |',
                      '|---|---:|---:|---:|---:|---:|'])
        for code, x in sorted(different, key=lambda pair: -abs(pair[1]['close_diff']))[:10]:
            diff = ' | '.join('—' if value is None else f'{value:+,.2f}'
                              for value in (x['close_diff'], x['volume_diff'], x['amount_diff']))
            lines.append(f"| {code} | {x['last_price']:.2f} | {x['close']:.2f} | {diff} |")
        if len(different) > 10:
            lines += ['', '仅列价差绝对值最大的 10 只，完整差异见逐股核对。']
    lines += ['', f"逐股核对与逐档记录：`data/minute/{result['day']}/check.json`、`detail.csv`。"]
    return '\n'.join(lines) + '\n'


def check(day=None, *, now=None):
    """独立日终核对，允许同日收盘文件补齐后重跑；未到最后一档结束时不报缺。"""
    now = (now or _now()).astimezone(BJ)
    day = day or now.date()
    if not exchange_calendar.is_session(day) or day > now.date() or (day == now.date() and now.strftime('%H:%M') <= '15:00'):
        return None
    folder = paths.DATA / 'minute' / str(day)
    closes, market_issue = _closes(day)
    plan = _plan(day)
    if not plan:
        return None
    history, calendar, first = minute_review.history(str(day))
    changes = minute_review.Changes(history, calendar, str(day))
    stocks, issues, missing = _replay(folder, plan['codes'], closes, changes)
    expected = len(stocks) * len(SLOTS)
    valid = sum(x['valid'] for x in stocks.values())
    comparable = Counter()
    for item in stocks.values():
        comparable.update(item['comparable'])
    result = dict(day=str(day), plan=plan, expected=expected, valid=valid, coverage=valid / expected if expected else None,
                  missing_slots=missing, issues=issues, market_issue=market_issue, stocks=stocks,
                  events=changes.events, comparable=comparable,
                  end_valid=sum(x['last_minute'] == '15:00' for x in stocks.values()))
    for key, prefix in (('close_diff', ''), ('volume_diff', 'volume_'), ('amount_diff', 'amount_')):
        diffs = [item[key] for item in stocks.values() if item[key] is not None]
        result[prefix + 'compared'] = len(diffs)
        result[prefix + 'different'] = sum(value != 0 for value in diffs)
    _write_text(json.dumps(result, ensure_ascii=False, indent=1, allow_nan=False), folder / 'check.json')
    if str(day) == calendar[-1]:
        _write_text(_report(result), paths.REPORTS / '分钟核对.md')
    minute_review.update(folder.parent, history, [d for d in calendar if d >= first])
    if paths.private_jobs():
        radar.review(folder, plan, SLOTS, history, calendar)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m ashare.minute', description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('capture', help='仅采当前分钟')
    cmd = commands.add_parser('check', help='离线核对当日或指定日')
    cmd.add_argument('--day', type=date.fromisoformat, metavar='YYYY-MM-DD')
    args = parser.parse_args(argv)
    try:
        if args.command == 'capture':
            msg = capture()
        else:
            result = check(args.day)
            if result and result['market_issue']:
                _error(_now(), f"check {result['day']} {result['market_issue']}")
            msg = (f"{result['day']} 有效 {result['valid']}/{result['expected']} 个报价点，"
                   f"末价可核 {result['compared']} 只" if result else '跳过：未到核对时间或无本机交易记录')
    except Exception as exc:
        msg = f'{args.command} {type(exc).__name__}: {exc}'
        if sys.stderr is not None:
            print(msg, file=sys.stderr)
        _error(_now(), msg)
        return 1
    if sys.stdout is not None:
        print(msg)
    return 0


if __name__ == '__main__':
    sys.exit(main())
