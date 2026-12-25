"""进化中心的市场证据。正式收盘、其后盘中观察、事后回执各按自身时点核对。"""
import csv
import json
from datetime import date, datetime
from hashlib import sha256
from math import isfinite

import pandas as pd

from . import board, exchange_calendar, flow_audit, paths, scout, scout_archive, sources, study_data, study_trend
from .evo_store import case_key
from .lab.archives import read_json


def _obj(value):
    return value if isinstance(value, dict) else {}


def _stamp(value):
    try:
        at = datetime.fromisoformat(value)
        if at.tzinfo:
            return at.astimezone(scout_archive.BJ).isoformat()
    except (ValueError, TypeError, OverflowError):
        pass
    return ''


def _finding(out, area, title, detail, source, priority=2):
    finding = dict(area=area, title=title, detail=detail, source=source, priority=priority)
    out['findings'].append(finding)
    return finding


def _summary(day):
    folder = paths.DAILY / day
    s = _obj(read_json(folder / 'summary.json'))
    if (s.get('day') == day and not s.get('partial_snapshot') and not (folder / 'rebuild_snapshot.pending').exists()
            and all(type(s.get(k)) is int and s[k] >= 0 for k in ('up', 'down'))):
        return s
    return {}


def _market(day, s):
    if not s:
        return
    rows = sources.saved_table(paths.DAILY / day / 'market.csv', require_date=True)
    if rows is None or not {'name', 'pct', 'close'} <= set(rows):
        return
    rows = rows[rows.name.fillna('').map(board.tradable_name)].set_index('code')
    for k in ('pct', 'close'):
        rows[k] = pd.to_numeric(rows[k], errors='coerce')
    if (not rows.empty and rows.close.gt(0).all() and rows.close.map(isfinite).all() and rows.pct.map(isfinite).all()
            and rows.pct.gt(0).sum() == s['up'] and rows.pct.lt(0).sum() == s['down']
            and s.get('flow_total', len(rows)) in (None, len(rows))):
        return rows


def _features(s):
    if (not s or not s['up'] + s['down'] or s.get('pool_missing')
            or not all(type(s.get(k)) is int and s[k] >= 0 for k in ('zt', 'zb', 'dt'))
            or not s['zt'] + s['zb']):
        return
    return (s['up'] / (s['up'] + s['down']), s['zb'] / (s['zt'] + s['zb']),
            s['zt'] / (s['zt'] + s['dt']) if s['zt'] + s['dt'] else None)


def _environment(out, s, rows, older):
    day = s['day']
    source = f'data/daily/{day}/summary.json'
    breadth = s['up'] / len(rows)
    tags = out['tags']
    tags.append('普涨' if breadth >= .7 else '普跌' if s['down'] / len(rows) >= .7 else '涨跌分化')
    if s.get('mood') in ('一般', '偏强', '偏弱', '强', '弱'):
        tags.append('涨停情绪' + s['mood'])
    detail = (f'{day} 主板 {len(rows)} 只，上涨 {s["up"]}、下跌 {s["down"]}，涨幅中位数 {rows.pct.median():+.2f}%，'
              f'涨至少 5% 的 {rows.pct.ge(5).sum()} 只，跌至少 5% 的 {rows.pct.le(-5).sum()} 只。')
    out['summary'].append(detail)
    out['cases'].append(dict(kind='环境', title=f'{day} {tags[0]}', detail=detail, source=f'data/daily/{day}/market.csv'))
    pools = []
    for key, title in [('zt', '涨停'), ('zb', '炸板'), ('dt', '跌停')]:
        n = s.get(key)
        ok = type(n) is int and n >= 0 and key not in (s.get('pool_missing') or [])
        pools.append(f'{title} {n if ok else "待核"}')
    base = _features(s)
    mood = '、'.join(pools) + (f'，炸板率 {base[1]:.1%}' if base else '')
    out['summary'].append(mood)
    _finding(out, 2, '涨跌分布与封板表现', detail + mood, source)
    nearby = []
    if base and None not in base:
        for d in older:
            other = _summary(d)
            values = _features(other)
            if values and None not in values and _market(d, other) is not None:
                distance = sum(abs(x - y) for x, y in zip(base, values)) / 3
                nearby.append((distance, d, values))
    if not nearby:
        out['gaps'].append('情绪池或历史截面不足，无法对照相似日。')
    else:
        nearest = sorted(nearby)[:3]
        out['similar'] = [d for _, d, _ in nearest]
        text = '、'.join(f'{d}（差 {delta*100:.1f} 个百分点）' for delta, d, _ in nearest)
        _finding(out, 2, '相似历史', f'按涨跌家数中上涨占比、炸板率、涨跌停中涨停占比的平均绝对差，'
                 f'{len(nearby)} 个历史日中最近为 {text}。仅比较截面。', source)

    labels = scout._industries(rows, older, out['gaps'])
    groups = rows.pct.groupby(labels[labels.ne('')]).agg(['size', 'median'])
    groups = groups[groups['size'] >= 5].sort_values('median')
    if not groups.empty:
        _finding(out, 2, '行业强弱', f'成员至少 5 只的 {len(groups)} 个行业，涨幅中位数最高为 '
                 f'{groups.index[-1]} {groups.iloc[-1]["median"]:+.2f}%，最低为 {groups.index[0]} '
                 f'{groups.iloc[0]["median"]:+.2f}%。', f'data/daily/{day}/market.csv')
    else:
        out['gaps'].append('行业可比样本不足。')
    flow = flow_audit.batch(paths.DAILY / day, False, len(rows))
    if flow.ok:
        net = flow.rows.net_main.dropna()
        _finding(out, 1, '个股资金方向', f'{flow.detail}，净流入 {net.gt(0).sum()} 只、净流出 {net.lt(0).sum()} 只。'
                 '仅统计可核个股，不外推全市场净额。', f'data/daily/{day}/market.csv')
    if not flow.ok or flow.count < len(rows):
        out['gaps'].append('收盘资金覆盖不足，' + flow.detail)


def _snapshot(day, kind):
    frame = sources.saved_table(paths.DAILY / day / f'{kind}.csv')
    if frame is None or not {'name', 'pct'} <= set(frame):
        return pd.Series(dtype=float)
    values = pd.to_numeric(frame.set_index('code').pct, errors='coerce')
    return values[values.map(isfinite) & frame.set_index('code').name.fillna('').map(board.tradable_name)]


def _intraday(out, prev, day, s, rows):
    auction = _snapshot(day, 'auction')
    noon = _snapshot(day, 'midday')
    out['intraday_day'] = day
    for name, data in [('竞价', auction), ('午间', noon)]:
        if data.empty:
            out['gaps'].append(f'{day} {name}行情缺档或待核。')
        else:
            out['summary'].append(f'{day} {name}主板 {len(data)} 只，涨幅中位数 {data.median():+.2f}%。')
    pool = sources.saved_table(paths.DAILY / prev / 'zt.csv')
    if (pool is None or len(pool) != s.get('zt') or 'zt' in (s.get('pool_missing') or [])
            or not {'boards', 'breaks'} <= set(pool) or not pool.code.isin(rows.index).all()):
        out['gaps'].append(f'{prev} 涨停池或开板记录不全，首板分组待核。')
        return
    first = pool[pd.to_numeric(pool.boards, errors='coerce').eq(1)].set_index('code')
    breaks = pd.to_numeric(first.breaks, errors='coerce')
    if first.empty or not breaks.ge(0).all():
        out['gaps'].append(f'{prev} 缺可核首板或开板次数。')
        return
    # 复用趋势研究的同分钟报价、采集时点、涨停价与跨池去重校验。
    quotes = {c: price for (c, delay), (price, pre, _) in study_trend._book(day).items()
              if delay == 5 and c in first.index and abs(pre - rows.at[c, 'close']) < .001}
    out['first_board'] = []
    for group, codes in [('未开板', breaks[breaks == 0].index), ('开板回封', breaks[breaks > 0].index)]:
        if codes.empty:
            continue
        pair = codes.intersection(auction.index).intersection(noon.index)
        delta = (noon[pair] - auction[pair]).median() if len(pair) else None
        valid = sum(c in quotes and quotes[c] is not None for c in codes)
        capped = sum(c in quotes and quotes[c] is None for c in codes)
        missing = len(codes) - valid - capped
        out['first_board'].append(dict(group=group, total=len(codes), paired=len(pair),
                                       delta_pp=None if delta is None else round(float(delta), 2),
                                       asks=valid, capped=capped, missing=missing))
        change = f'涨幅变化中位数 {delta:+.2f} 个百分点' if delta is not None else '变化待核'
        detail = (f'{prev} 首板 {group} {len(codes)} 只，{day} 竞价至午间配对 {len(pair)} 只，{change}。'
                  f'09:35 涨停价下有卖一 {valid} 只，封板或卖一触顶 {capped} 只，报价待核 {missing} 只。报价不保证成交。')
        _finding(out, 5, '首板' + group, detail, f'data/daily/{prev}/zt.csv')
        if missing or len(pair) < len(codes):
            out['gaps'].append(f'{day} {group}组缺竞价午间配对 {len(codes)-len(pair)} 只、缺有效 09:35 档 {missing} 只。')


def _coverage(out, day, through, selected):
    # 只用逐股研究封存与对应回执。load() 还会重查决策目录，此处只核对公开原件。
    studied, scope, reviewed = set(), set(), set()
    incomplete = False
    replay = 0
    for file in sorted((paths.DATA / 'scout' / day).glob('*/scan.json')):
        try:
            raw = file.read_bytes()
            record = json.loads(raw)
            at = _stamp(record['at'])
            if at[:10] > through:
                continue
            version = file.parent.name
            scan = record['scan']
            if (sha256(raw).hexdigest() != version or record['day'] != day or scan['day'] != day
                    or record['target'] != str(exchange_calendar.next_session(date.fromisoformat(day)))):
                raise ValueError
            if record['mode'] == 'replay' and at[:10] > day:
                replay += 1
                continue
            if record['mode'] != 'seal' or not day+'T15:00' <= at < day+'T21:38':
                raise ValueError
            record.update(version=version, changed=[])
            result = scout_archive.results(record, date.fromisoformat(day))
            incomplete |= bool(result['invalid'])
            scope.update(c for c, r in scan['universe'].items() if r['groups'])
            studied.update(c for c, r in result['states'].items() if r['studied'])
            reviewed.update(c for c, r in result['states'].items() if r['reviewed'])
        except scout_archive.BAD:
            incomplete = True
    confirmed = selected & studied
    pending = set() if incomplete else (selected & scope) - confirmed
    unknown = selected - confirmed - pending
    audit = dict(model_inputs=[], gaps=[], sources=[], rows=[])
    study_data._model_inputs(day, audit)
    counts = sum(r['prospective'] for r in audit['model_inputs'])
    out.setdefault('coverage', {})[day] = dict(selected=len(selected), studied=len(confirmed),
                                              reviewed=len(confirmed & reviewed), unstudied=len(pending),
                                              unknown=len(unknown), replay=replay, market_calls=counts)
    detail = (f'{day} 四榜去重 {len(selected)} 只，当日有效逐股 AI 研究 {len(confirmed)} 只，其中有复核回执 '
              f'{len(confirmed & reviewed)} 只。封存范围内未研究 {len(pending)} 只，无法确认 {len(unknown)} 只。'
              f'历史重演 {replay} 版、当日盘面摘要回执 {counts} 份及事后补研均不计入当日逐股覆盖。')
    title = '本期选股与实际 AI 覆盖' if day == out['day'] else '上期选股与实际 AI 覆盖'
    _finding(out, 10, title, detail, f'data/daily/{day}/picks.csv', 1 if unknown or pending else 2)
    if incomplete or unknown:
        out['gaps'].append(f'{day} 逐股封存或回执不全，不能把缺证据的股票判为未研究。')
    return studied, scope - studied if not incomplete else set()


def _selection(out, day, through, rows, following=None):
    try:
        picks, complete = scout._lists(day, rows, out['gaps'])
    except (TypeError, KeyError, ValueError, AttributeError):
        out['gaps'].append(f'{day} 四榜字段待核。')
        return
    selected = set(picks)
    studied, pending = _coverage(out, day, through, selected)
    if following is None or not complete:
        return
    current = out['day']
    sample = following.loc[following.index.intersection(rows.index)]
    outside = sample[~sample.index.isin(selected)]
    inside = sample[sample.index.isin(selected)]
    missed = outside[outside.pct >= 5].sort_values('pct', ascending=False)
    text = (f'{day} 四榜与 {current} 收盘配对 {len(inside)}/{len(selected)} 只，次日涨至少 5% 的 '
            f'{inside.pct.ge(5).sum()} 只，下跌 {inside.pct.lt(0).sum()} 只。榜外配对 {len(outside)} 只，'
            f'涨至少 5% 的 {len(missed)} 只，下跌 {outside.pct.lt(0).sum()} 只。仅核名单覆盖，未验证可成交性。')
    finding = _finding(out, 3, '次日榜外大涨与反例', text, f'data/daily/{day}/picks.csv')
    finding['track_pairs'] = True
    if len(inside) < len(selected):
        out['gaps'].append(f'{day} 名单中 {len(selected)-len(inside)} 只缺次日可比收盘。')
    examples = [('遗漏', missed.head(2), '榜外大涨'), ('失败', inside[inside.pct < 0].nsmallest(1, 'pct'), '榜内下跌')]
    pair = {}
    if not missed.empty:
        # 同为榜外，按前一日涨幅就近取下跌反例，杜绝只列事后赢家。
        losses = outside[outside.pct < 0]
        nearest = (rows.loc[losses.index, 'pct'] - rows.at[missed.index[0], 'pct']).abs().nsmallest(1)
        examples.append(('失败', losses.loc[nearest.index], '榜外相近前日涨幅反例'))
        if not nearest.empty:
            pair = {missed.index[0]: 'missed', nearest.index[0]: 'counter'}
            finding['pair'] = dict(signal=day, close=current)
    for kind, frame, label in examples:
        for code, row in frame.iterrows():
            status = '有研究回执' if code in studied else '封存内未研究' if code in pending else '无法确认'
            detail = (f'{day} 涨跌幅 {rows.at[code, "pct"]:+.2f}%，当日逐股 AI 研究{status}。'
                      f'{current} 收盘 {row.pct:+.2f}%。仅据当时名单对照，原因待核。')
            case = dict(kind=kind, title=f'{label} · {row["name"]} {code}', detail=detail,
                        source=f'data/daily/{current}/market.csv')
            out['cases'].append(case)
            if code in pair:
                finding['pair'][pair[code]] = dict(code=code, case=case_key(case))


def _external(out, through, days):
    for symbol, label in [('us.INX', '标普500'), ('us.IXIC', '纳斯达克'), ('hkHSI', '恒生指数')]:
        # 美股当地交易日收盘在北京时间次日，不能取截止日同名行。
        closes = {}
        try:
            with (paths.DATA / 'overseas' / f'{symbol}.csv').open(encoding='utf-8-sig') as f:
                for row in csv.DictReader(f):
                    d = row['date']
                    if d > through or (symbol.startswith('us.') and d == through):
                        continue
                    price = float(row['close'])
                    if str(date.fromisoformat(d)) == d and price > 0 and isfinite(price):
                        closes[d] = price
        except (OSError, ValueError, TypeError, KeyError, csv.Error):
            closes.clear()
        if len(closes) < 2:
            out['gaps'].append(f'{label}缺可比收盘。')
            continue
        a, b = sorted(closes)[-2:]
        _finding(out, 2, '海外对照 · ' + label, f'当地 {b} 较 {a} 收盘 {closes[b]/closes[a]-1:+.2%}，仅作背景。',
                 f'data/overseas/{symbol}.csv')
    for day in days:
        root = paths.DATA / 'research-evidence' / day / 'notice'
        receipts = read_json(root / 'raw' / 'pdf_receipts.json')
        index = _obj(read_json(root / 'index.json'))
        if not isinstance(receipts, list) or index.get('day') != day:
            continue
        announcements = _obj(index.get('announcements'))
        events = {}
        for item in receipts:
            if not isinstance(item, dict) or not isinstance(item.get('id'), str):
                continue
            event = _obj(announcements.get(item['id']))
            at = _stamp(item.get('received'))[:10]
            if (event.get('day') == day and day <= at <= through and item.get('http') == 200
                    and item.get('sha256') and item['sha256'] == _obj(event.get('pdf')).get('sha256')
                    and isinstance(event.get('code'), str) and board.is_main(event['code'])
                    and board.tradable_name(event.get('secName') or '') and event.get('title')):
                events[item['id']] = event
        if events:
            example = next(iter(events.values()))
            _finding(out, 11, '公告事件核对', f'{day} 披露的样本中，截至 {through} 有 {len(events)} 份 PDF 回执匹配，'
                     f'如{example["secName"]}《{example["title"]}》。事后补查，盘中可见性待核。',
                     f'data/research-evidence/{day}/notice/index.json')
            return
    out['gaps'].append('未见截止日前可核的公告事件回执。')


def analyze(day: str) -> dict:
    """截止北京时间指定自然日，只读正式市场档和研究证据。"""
    out = dict(day=None, tags=[], summary=[], gaps=[], findings=[], cases=[])
    if str(date.fromisoformat(day)) != day:
        raise ValueError('日期须为 YYYY-MM-DD')
    days = []
    for folder in sorted(paths.DAILY.glob('????-??-??'), reverse=True):
        if folder.name > day or not folder.is_dir():
            continue
        try:
            d = date.fromisoformat(folder.name)
        except ValueError:
            continue
        if exchange_calendar.is_session(d) is not False:
            days.append(folder.name)
    for i, current in enumerate(days):
        summary = _summary(current)
        rows = _market(current, summary)
        if rows is not None:
            break
        out['gaps'].append(f'{current} 缺完整收盘或摘要与行情不符，未作为正式收盘。')
    else:
        out['gaps'].append(f'截至 {day} 未找到完整收盘。')
        return out
    out['day'] = current
    older = days[i+1:]
    _environment(out, summary, rows, older)
    _selection(out, current, day, rows)
    previous = older[0] if older and str(exchange_calendar.next_session(date.fromisoformat(older[0]))) == current else None
    prior = _summary(previous) if previous else {}
    prior_rows = _market(previous, prior)
    if prior_rows is not None:
        _selection(out, previous, day, prior_rows, rows)
    else:
        out['gaps'].append('前一交易日收盘缺档，无法判定名单遗漏与反例。')
    if i and str(exchange_calendar.next_session(date.fromisoformat(current))) == days[0]:
        _intraday(out, current, days[0], summary, rows)
    elif prior_rows is not None:
        _intraday(out, previous, current, prior, prior_rows)
    else:
        out['gaps'].append('缺连续交易日，前日首板分组待核。')
    _external(out, day, days)
    return out
