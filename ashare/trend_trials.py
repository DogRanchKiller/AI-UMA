"""回踩研究。先封存当日证据，再按市场日推进价格观察和独立等权模拟。"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import gzip
import io
import json
import math
import os
from pathlib import Path
from statistics import fmean, median
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd

from . import board, exchange_calendar, flow_audit, lens_trend
from .horizons import EPS
from .lab import archives, flow_events


BJ = timezone(timedelta(hours=8))
FEE = .003
DELAYS = (5, 10, 15)
WINDOWS = (1, 3, 5, 10, 20)
RULES = {
    'primary': '当日历史行业剔除自身后至少五只有效同行，涨幅中位数为正',
    'secondary': '逐来源当日净额为正、20 日斜率为正且 R²≥0.5，分别对照',
    'entry': '次日开盘，涨停或确认停牌留现金，缺档未知，不补仓。延迟用当分钟卖一',
    'exit': '入场算第一日，第五日收盘。跌停或停牌顺延至首个可卖开盘',
    'fee': FEE, 'windows': list(WINDOWS), 'delay': list(DELAYS),
    'universe': '当日主板快照排除ST、退市整理和N/C股，近40日至少30笔，最近22日连续，沿用回踩守住阶段',
    'sample': '同日同证据可核全组与满足条件子集等权，未结整日待核。两组不同时从最早样本起取不重叠轮次，含顺延。',
    'stress': '费用翻倍、去最好5%日、各组错过最大正收益一笔、延迟5/10/15分钟',
    'review': '至少60个新收盘日，行业前30个不重叠有效单元，随后10个单元留验。'
              '最低改善每轮0.2个百分点，五单元分块95%区间下界须正，压力或留验逆转继续观察。'
              '只评审行业，其他条件仅探索。第40个单元封卷，不自动启用。',
}


def _now():
    return datetime.now(BJ)


def _seal(path, obj):
    """同一批次只认首份完整档。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as f:
        json.dump(obj, f, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    tmp = Path(f.name)
    try:
        os.link(tmp, path)
    except FileExistsError:
        pass
    finally:
        tmp.unlink(missing_ok=True)


def _identity(data, days):
    """归档按日期排序。跳过多年无关的前缀，避免加载整张身份表。"""
    path = data / 'research/long-audit/identity/identity.csv.gz'
    if not days or not path.is_file():
        return {}
    start, stop = min(days).encode(), max(days).encode()
    buf = io.BytesIO()
    with gzip.open(path) as f:
        if f.readline().strip() != b'date,code,st':
            return {}
        while chunk := f.read(1 << 20):
            chunk += f.readline()
            if chunk[:10] > stop:
                break
            if chunk.rstrip().rsplit(b'\n', 1)[-1][:10] >= start:
                buf.write(chunk)
    if not buf.tell():
        return {}
    buf.seek(0)
    table = pd.read_csv(buf, names=['date', 'code', 'st'])
    table = table[table.date.isin(days) & ~table.duplicated(['date', 'code'], keep=False)]
    return {day: set(group.code) for day, group in table[table.st == 0].groupby('date')}


def _market(data, days):
    fields = ['open', 'high', 'low', 'close', 'preclose', 'volume', 'adj']
    path = data / 'bars.csv.gz'
    if not path.is_file():
        return pd.DataFrame()
    parts = []
    for frame in pd.read_csv(path, chunksize=60000, float_precision='round_trip'):
        parts.append(frame.loc[frame.date.isin(days)])
    frame = pd.concat(parts, ignore_index=True)
    frame = frame[~frame.duplicated(['date', 'code'], keep=False)]
    frame = frame.set_index(['date', 'code']).sort_index()
    for field in fields + ['amount']:
        frame[field] = pd.to_numeric(frame.get(field), errors='coerce')
    valid = (np.isfinite(frame[fields]).all(axis=1) & frame[fields].gt(0).all(axis=1)
             & frame.low.le(frame[['open', 'close']].min(axis=1))
             & frame.high.ge(frame[['open', 'close']].max(axis=1)))
    frame['halt'] = frame.volume.eq(0) & frame.amount.eq(0) & frame.open.eq(0)
    frame.loc[~valid, fields] = np.nan
    return frame


def _fit(close):
    # factor_panel.observations 的同一回归，只取入选股票的末窗。
    t = np.arange(20) - 9.5
    y = close[-20:] - close[-20:].mean()
    slope = float(t @ y / (t @ t))
    fit = float(slope ** 2 * (t @ t) / (y @ y)) if y @ y > 0 else None
    return slope / float(close[-1]), fit


def _signals(data, day, dates, market, identity, sectors):
    folder = data / 'daily' / day
    quotes = market.loc[day].dropna(subset=['close'])
    flows = {}
    daily = (folder / 'market.csv').is_file()
    if daily:
        batch = flow_audit.batch(folder, False, len(quotes))
        info = archives.read_json(folder / 'summary.json') or {}
        if (not batch.quotes_ok or 'close' not in batch.rows or info.get('day', day) != day
                or info.get('partial_snapshot') or (folder / 'rebuild_snapshot.pending').exists()):
            return None
        rows = batch.rows
        matches = pd.to_numeric(rows.close, errors='coerce').round(2).eq(quotes.close.reindex(rows.index).round(2))
        universe = rows.index[matches]
        if not batch.issue and (not info or (info.get('flow_source') or '东财') == batch.source):
            flows[batch.source] = rows.net_main
    else:
        universe = quotes.index.intersection(identity.get(day, set()))
    if not len(universe):
        return None
    quotes = quotes.loc[universe]
    label, ft = flow_events._ft(data / 'research/flow_257/ftshare', day, '1530')
    now = _now()
    if label and (day < str(now.date()) or now.strftime('%H:%M') >= '15:30'):
        flows[label] = ft.where(ft.abs().le(quotes.amount.reindex(ft.index)))
    origin = next((key for key in ('BaoStock历史行业', '证监会季表') if key in sectors), '')
    groups = sectors.get(origin, pd.Series(dtype=str)).reindex(universe)
    changes = (quotes.close / quotes.preclose - 1).round(10)
    peers = {k: changes.loc[idx].to_dict() for k, idx in groups.groupby(groups).groups.items()}

    # 只把昨日可能收盘突破的股票送到现有阶段判定，不逐股重算整条历史。
    grid = market.reindex(pd.MultiIndex.from_product([dates, universe]))
    c, h, low, adj = (grid[k].to_numpy().reshape(len(dates), -1) for k in ('close', 'high', 'low', 'adj'))
    known = np.isfinite(c[-21:]).all(axis=0)
    valid = np.isfinite(c[-22:]).all(axis=0) & (np.isfinite(c).sum(axis=0) >= 30)
    scale = adj[-22:] / adj[-1]
    c, h, low = c[-22:] * scale, h[-22:] * scale, low[-22:] * scale
    hits = []
    for i in np.flatnonzero(valid & (c[-2] > h[:-2].max(axis=0) * (1 + EPS))):
        state, level = lens_trend._phases(c[:, i], h[:, i], low[:, i])
        if state[-1] != 5:
            continue
        code = universe[i]
        sector = groups.get(code)
        sector = None if pd.isna(sector) else str(sector)
        others = {k: v for k, v in peers.get(sector, {}).items() if k != code}
        mid = median(others.values()) if len(others) >= 5 else None
        slope, fit = _fit(c[:, i])
        net = {k: float(s[code]) for k, s in flows.items() if pd.notna(s.get(code))}
        hits.append(dict(code=code, close=float(c[-1, i]), adj=float(adj[-1, i]), platform=float(level[-2]),
                         sector=sector, peers=others, median=mid, net=net, slope20=slope, fit20=fit,
                         flags={'同行': None if mid is None else mid > 0,
                                '稳定': None if fit is None else slope > 0 and fit >= .5,
                                **{k: v > 0 for k, v in net.items()}}))
    return dict(day=day, identity='当日快照' if daily else '逐日非ST档', universe=len(universe),
                known=int(known.sum()), eligible=int(valid.sum()), sector_source=origin, flows=list(flows), hits=hits)


def _minute(data, day, delay):
    hm = f'09:{30 + delay}'
    result = {}
    for group in ('slots', 'radar'):
        slot = archives.read_json(data / 'minute' / day / group / (hm.replace(':', '') + '.json'))
        if not slot or slot.get('day') != day or slot.get('minute') != hm or slot.get('source') != '腾讯':
            continue
        for code, row in slot.get('rows', {}).items():
            if row.get('issues') != []:
                continue
            try:
                stamp = datetime.strptime(row['quote_at'], '%Y%m%d%H%M%S').replace(tzinfo=BJ)
                received = datetime.fromisoformat(row['collected_at']).astimezone(BJ)
                ask, size = float(row['ask']), float(row['ask_volume'])
                if (stamp.strftime('%Y-%m-%d %H:%M') == day + ' ' + hm and stamp <= received
                        and stamp.minute == received.minute and (received-stamp).seconds < 60
                        and 0 < ask < math.inf and 1 <= size < math.inf):
                    result.setdefault(code, ask)
            except (ValueError, KeyError, TypeError):
                continue
    return result


def _outcome(hit, path, asks):
    """path 按市场日对齐。缺报价不能推断为停牌或用下笔替代。"""
    base = hit['close'] * hit['adj']
    floor = hit['platform'] * hit['adj'] * (1 - EPS)
    result = dict(price={}, age=len(path), state='未到期', delayed={})
    lows, closes = [], []
    for i, bar in enumerate(path[:20], 1):
        if bar is None or not math.isfinite(bar.close):
            break
        lows.append(bar.low * bar.adj)
        closes.append(bar.close * bar.adj)
        if i in WINDOWS:
            result['price'][i] = (closes[-1] / base - 1, min(0., min(lows) / base - 1), min(closes) < floor)
    if not path:
        return result
    first = path[0]
    if first is not None and first.halt:
        result.update(state='停牌留现', net=0., delayed={n: 0. for n in DELAYS}, end=5)
        return result
    if first is None or not math.isfinite(first.open):
        result['state'] = '缺档'
        return result
    up = board.limit_up(round(first.preclose, 2))
    blocked = round(first.open, 2) >= up
    if blocked:
        result.update(state='涨停留现', net=0., end=5)
    else:
        result['entry'] = first.open
    marks = []
    for i, bar in enumerate(path, 1):
        if bar is not None and bar.halt:
            marks.append(marks[-1])
            continue
        if bar is None or not math.isfinite(bar.close):
            if not blocked:
                result['state'] = '缺档'
            return result
        sale = bar.close if i == 5 else bar.open
        marks.append(bar.close * bar.adj / (first.open * first.adj) - 1 - FEE / 2)
        if i < 5 or round(sale, 2) <= board.limit_down(round(bar.preclose, 2)):
            continue
        value = sale * bar.adj / first.adj
        if not blocked:
            marks[-1] = value / first.open - 1 - FEE
            result.update(state='顺延卖出' if i > 5 else '卖出', net=marks[-1], end=i, marks=marks, exit=sale)
        for delay, ask in asks.items():
            if board.limit_down(round(first.preclose, 2)) <= ask < up:
                result['delayed'][delay] = value / ask - 1 - FEE
        return result
    if not blocked and len(path) >= 5:
        result['state'] = '顺延中'
    return result


def _ledger(data, root, days, market, batches):
    positions = {d: i for i, d in enumerate(days)}
    results = []
    universe = {h['code'] for b in batches for h in b['hits']}
    quotes = market[market.index.get_level_values('code').isin(universe)]
    bars = {r.Index: r for r in quotes.itertuples()}
    for batch in batches:
        day = batch['day']
        i = positions[day]
        future = days[i+1:]
        codes = [hit['code'] for hit in batch['hits']]
        if not codes:
            continue
        final = root / 'follow' / day / 'final.json'
        snapshot = final.parent / (days[-1] + '.json')
        saved = archives.read_json(final) if batch['forward'] else None
        if batch['forward'] and (not saved or saved['through'] > days[-1]):
            saved = archives.read_json(snapshot)
        if saved and saved['through'] <= days[-1]:
            book = saved['outcomes']
            for outcome in book.values():
                for key in ('price', 'delayed'):
                    outcome[key] = {int(k): v for k, v in outcome[key].items()}
            results.append((i, day, [(hit['flags'], book[hit['code']]) for hit in batch['hits']]))
            continue
        slots = {n: _minute(data, future[0], n) for n in DELAYS} if future else {}
        book = {}
        for hit in batch['hits']:
            code = hit['code']
            asks = {n: group[code] for n, group in slots.items() if code in group}
            outcome = _outcome(hit, [bars.get((d, code)) for d in future], asks)
            book[code] = outcome
            if batch['forward']:
                outcome['asks'] = asks
        results.append((i, day, [(hit['flags'], book[hit['code']]) for hit in batch['hits']]))
        if batch['forward'] and future:
            done = len(future) >= 20 and all(v['state'] != '顺延中' for v in book.values())
            file = final if done else snapshot
            if not file.exists():
                _seal(file, dict(signal=day, through=future[-1], outcomes=book))
    return results


def _pairs(results, key):
    pairs, counts = [], Counter()
    for i, day, rows in results:
        base = [r for flags, r in rows if flags.get(key) is not None]
        pick = [r for flags, r in rows if flags.get(key)]
        counts['all'] += len(rows)
        counts['known'] += len(base)
        counts['picked'] += len(pick)
        counts['unknown'] += not base
        counts['empty'] += bool(base) and not pick
        if rows[0][1]['age'] < 5:
            continue
        counts['missed'] += sum(flags.get(key) is False and r.get('net', 0) > 0 for flags, r in rows)
        if not pick:
            continue
        # 任何原始权重不明都不能删掉坏结果后再归一化。
        if not all('net' in r for r in base):
            counts['incomplete'] += 1
            continue
        pairs.append((i, day, base, pick))
    return pairs, counts


def _independent(pairs):
    end = -1
    selected = []
    for pair in pairs:
        start, _, base, pick = pair
        if start < end or len(base) == len(pick):
            continue
        selected.append(pair)
        end = start + max(r['end'] for r in base)
    return selected


def _returns(pairs, scenario=None):
    def portfolio(rows):
        if scenario in DELAYS:
            return fmean(r['delayed'][scenario] for r in rows)
        net = [r['net'] - (FEE if scenario == '双费' and 'entry' in r else 0) for r in rows]
        if scenario == '错过':
            net[net.index(max(net))] = min(max(net), 0.)
        return fmean(net)

    values = []
    for _, _, base, pick in pairs:
        if scenario in DELAYS and any(scenario not in r['delayed'] for r in base):
            continue
        a, b = portfolio(base), portfolio(pick)
        values.append((a, b, b-a))
    return values


def _drawdown(pairs, index):
    if not pairs:
        return '—'
    peak = nav = 1.
    worst = 0.
    for pair in pairs:
        rows = pair[index]
        for t in range(max(r['end'] for r in pair[2])):
            total = nav * (1 + fmean(r['marks'][t] if t < len(r.get('marks', ())) else r['net'] for r in rows))
            peak = max(peak, total)
            worst = min(worst, total / peak - 1)
        nav = total
    return f'{worst:.2%}'


def _interval(values):
    if len(values) < 30:
        return None
    # 相邻五轮作为一个循环时间块，保持块内顺序和相关性。
    x = np.array([row[2] for row in values])
    starts = np.random.default_rng(1218).integers(len(x), size=(3000, math.ceil(len(x)/5), 1))
    sample = x[(starts + np.arange(5)) % len(x)].reshape(3000, -1)[:, :len(x)]
    return np.quantile(sample.mean(axis=1), [.025, .975])


def _table(title, columns, rows, note):
    return dict(title=title, columns=columns, rows=[[str(cell) for cell in row] for row in rows], note=note)


def _means(values):
    if not values:
        return ['—', '—', '未知']
    a, b, delta = map(fmean, zip(*values))
    return [f'{a:+.2%}', f'{b:+.2%}', f'{delta*100:+.2f}']


def _transactions(label, days, group, results):
    hits = {batch['day']:batch['hits'] for batch in group}
    rows = []
    for i, day, batch in reversed(results):
        for hit, (flags, outcome) in zip(hits[day], batch, strict=True):
            entered = 'entry' in outcome
            sold = 'exit' in outcome
            rows.append([day, hit['code'][2:], f"{hit['platform']:.2f}",
                         {True:'正',False:'非正',None:'待核'}[flags['同行']], outcome['state'],
                         days[i+1] if entered else '—', f"{outcome['entry']:.2f}" if entered else '—',
                         days[i+outcome['end']] if sold else '—', f"{outcome['exit']:.2f}" if sold else '—',
                         f"{outcome['net']:+.2%}" if 'net' in outcome else '—'])
    return _table(label + ' · 逐笔核对', ['观察日','代码','原平台','同行中位数','状态','入场日','开盘价','退出日','退出价','净收益'],
                  rows, '按观察日倒序。价格为当日实际报价，收益按复权口径扣费。留现按零收益，未结或缺档列为 —。')


def _sections(label, results, keys, n_days):
    rows = [r for _, _, batch in results for _, r in batch]
    prices = []
    for n in WINDOWS:
        seen = [r['price'][n] for r in rows if n in r['price']]
        pending = sum(r['age'] < n for r in rows)
        stats = ['—'] * 3 if not seen else [f'{fmean(column):.2%}' for column in zip(*seen)]
        prices.append([f'{n}日', f'{len(seen)}/{pending}/{len(rows)-pending-len(seen)}', *stats])
    status = Counter(r['state'] for r in rows)
    filled = [r['net'] for r in rows if 'net' in r and 'entry' in r]
    trade = [['已卖出 / 其中顺延', f"{len(filled)} / {status['顺延卖出']}"],
             ['涨停 / 停牌留现', f"{status['涨停留现']} / {status['停牌留现']}"],
             ['未到期 / 顺延中 / 缺档', f"{status['未到期']} / {status['顺延中']} / {status['缺档']}"],
             ['已卖出均值 / 最差', f'{fmean(filled):+.2%} / {min(filled):+.2%}' if filled else '—']]
    coverage, returns, stress, risk = [], [], [], []
    for key in keys:
        pairs, c = _pairs(results, key)
        coverage.append([key, f"{c['known']}/{c['all']}", c['picked'], f"{c['empty']}/{c['unknown']}", c['missed']])
        returns.append([key, f"{len(pairs)}/{c['incomplete']}", *_means(_returns(pairs))])
        independent = _independent(pairs)
        risk.append([key, len(independent), _drawdown(independent, 2), _drawdown(independent, 3),
                     _means(_returns(independent))[2]])
        if key == '同行':
            primary = independent
            for title, sample in [('前段', pairs[:len(pairs)//2]), ('后段', pairs[len(pairs)//2:])]:
                stress.append([title, len(sample), *_means(_returns(sample))])
            for scenario in ('双费', '错过', *DELAYS):
                values = _returns(pairs, scenario)
                name = f'延迟{scenario}分' if scenario in DELAYS else scenario
                stress.append([name, len(values), *_means(values)])
            trimmed = sorted(_returns(pairs), key=lambda x: x[2], reverse=True)[math.ceil(len(pairs)*.05):]
            stress.append(['去最好5%', len(trimmed), *_means(trimmed)])
    interval = _interval(_returns(primary))
    ci = '待满30轮' if interval is None else f'{interval[0]*100:+.2f} 至 {interval[1]*100:+.2f} 个百分点'
    return [
        _table(label + ' · 价格结构', ['期限', '可核/待/缺', '涨跌', '不利', '失守'], prices,
               f'{n_days} 个有效收盘日，{len(rows)} 股次。观察日起算复权涨跌、区间最低相对原收盘的不利幅度均值、曾收盘跌破原平台占比。缺日整段待核。'),
        _table(label + ' · 独立模拟', ['原候选', '股次或净收益'], trade,
               '次日开盘至第5个市场日收盘，满足T+1。涨停或确认停牌不买，份额留现金；跌停或停牌顺延至可卖开盘。往返扣0.30%。等权小额模拟，未验证排队、整手和冲击。'),
        _table(label + ' · 条件覆盖', ['单加', '可核/原', '入选', '空/缺日', '漏赢'], coverage,
               '每次只加一项。同行剔除自身后至少5只，涨幅中位数为正。资金按来源分列当日净入。稳定为20日斜率正且R²≥0.5。空/缺指有证据却无入选、全无证据的候选日。漏赢只数可核却被排除且已盈利的股次。'),
        _table(label + ' · 五日同日等权', ['条件', '配对/缺日', '原组', '子集', '差值'], returns,
               '原组只含当天该证据可核的回踩股，子集取其中满足条件者。两组都有样本才配对，任一笔未结则整日不计。先股后日等权，差值单位为百分点，日期可能重叠。'),
        _table(label + ' · 同行压力对照', ['情景', '日', '原组', '子集', '差值'], stress,
               '按时间对半分。双费扣0.60%，错过各组最大盈利一笔改留现。延迟用09:35、09:40、09:45当分钟有效卖一，有一股缺报则整日未验证。去掉改善最大的5%日期，向上取整。'),
        _table(label + ' · 不重叠模拟', ['条件', '轮', '原回撤', '新回撤', '差值'], risk,
               f'只取两组不同的完整轮次，最迟退出后才启动下一轮。按每日收盘估值、扣费后净值算最大回撤。同行按连续5轮分块重抽的95%差值区间为{ci}。其余为探索，不据此择优。')]


def _review(results, count):
    pairs = _independent(_pairs(results, '同行')[0])
    first, last = pairs[:30], pairs[30:40]
    discovery = _returns(first)
    interval = _interval(discovery)
    review = '积累中'
    if count >= 60 and len(first) == 30:
        tests = [_returns(first, s) for s in ('双费', '错过', *DELAYS)]
        tests.append(sorted(discovery, key=lambda x: x[2])[:-2])
        if interval[0] <= 0 or fmean(x[2] for x in discovery) < .002:
            review = '改善不足或区间未过零'
        elif any(not v or fmean(x[2] for x in v) <= 0 for v in tests):
            review = '压力未通过或缺档'
        elif any(len(v) < len(first) for v in tests[:-1]):
            review = '分钟覆盖不足'
        elif len(last) < 10:
            review = '等待留验'
        else:
            review = '可人工复核' if fmean(x[2] for x in _returns(last)) > 0 else '留验未通过'
    # 未满十轮不展示留验期的任何分组结果。
    visible = results
    if len(first) == 30:
        visible = [row for row in results if row[0] <= first[-1][0]]
    reveal = len(last) == 10 and count >= 60
    ci = '待满30轮' if interval is None else f'{interval[0]*100:+.2f} 至 {interval[1]*100:+.2f} 个百分点'
    rows = [['新交易日', f'{count} / 60'], ['独立到期', f'{len(first)} / 30'],
            ['留验进度', f'{len(last)} / 10'], ['留验差值', _means(_returns(last))[2] + ' 个百分点' if reveal else '封存中'],
            ['首30轮95%区间', ci], ['评审状态', review]]
    return visible, _table('前向登记 · 同行', ['项目', '进度'], rows, RULES['review'] + '分组表只展示前30轮截止日以前的判断。')


def build(data: Path, asof: str, *, archive=True) -> dict:
    """离线重放截至 asof 的收盘。仅读市场档，全部研究记录置于传入目录下。"""
    now = _now()
    stop = min(date.fromisoformat(asof), now.date() - timedelta(days=now.hour < 15))
    if stop.year not in exchange_calendar.HOLIDAYS:
        return dict(summary=exchange_calendar.coverage_warning(stop), sections=[])
    root = data / 'trend_research' / 'retests-v1'
    sealed = {file.stem: file for file in (root / 'signals').glob('????-??-??.json') if archive and file.stem <= str(stop)}
    start = min(stop - timedelta(days=165), date.fromisoformat(min(sealed)) if sealed else stop)
    days = [str(d) for d in (start + timedelta(days=i) for i in range((stop-start).days+1))
            if exchange_calendar.is_session(d)]
    if len(days) < 30:
        return dict(summary='交易日历不足，回踩对照待核。', sections=[])
    market = _market(data, days)
    if market.empty:
        return dict(summary='缺有效日线，回踩对照待核。', sections=[])
    registration = root / 'registration.json'
    if archive and not registration.exists():
        _seal(registration, dict(at=now.isoformat(), rules=RULES))
    if archive and (archives.read_json(registration) or {}).get('rules') != RULES:
        raise ValueError('回踩研究登记不一致，停止混用版本')
    recent = [day for day in days[29:][-60:] if day in market.index.levels[0] and day not in sealed]
    identity = _identity(data, [d for d in recent if not (data / 'daily' / d / 'market.csv').is_file()])
    sectors = archives.industries(data / 'research/model-lab/sources', recent)
    batches = []
    for day, path in sealed.items():
        batch = archives.read_json(path)
        if not batch or batch.get('day') != day or not batch.get('forward'):
            raise ValueError(f'{day} 前向档损坏，请从原始备份恢复')
        batches.append(batch)
    for day in recent:
        i = days.index(day)
        batch = _signals(data, day, days[max(0, i-39):i+1], market, identity, sectors.get(day, {}))
        if not batch:
            continue
        # 盘后至下一交易日集合竞价前才有资格进入前向档，过去的重算始终单列。
        forward = False
        if archive and day == days[-1] and batch['identity'] == '当日快照' and batch['eligible']:
            stamp = _now()
            nxt = exchange_calendar.next_session(date.fromisoformat(day))
            forward = (stamp.date() == date.fromisoformat(day) or
                       (nxt is not None and (str(stamp.date()), stamp.strftime('%H:%M')) < (str(nxt), '09:15')))
            if forward:
                batch['sealed'] = stamp.isoformat()
        batch['forward'] = forward
        if forward:
            _seal(root / 'signals' / (day + '.json'), batch)
        batches.append(batch)
    if not batches:
        return dict(summary='未找到可核的当日身份与行情，回踩对照待核。', sections=[])
    batches.sort(key=lambda b: b['day'])
    sections = []
    counts = []
    for forward, label in ((False, '历史回放'), (True, '前向观察')):
        group = [b for b in batches if b['forward'] == forward]
        results = _ledger(data, root, days, market, group)
        counts.append(f'{label}{len(group)}日、{sum(len(b["hits"]) for b in group)}股次')
        if forward:
            results, review = _review(results, len(group))
            sections.append(review)
        if group:
            keys = ['同行', *sorted({k for b in group for k in b['flows']}), '稳定']
            shown = len(group) if not results else sum(b['day'] <= results[-1][1] for b in group)
            sections.extend(_sections(label, results, keys, shown))
            sections.append(_transactions(label, days, group, results))
    latest = batches[-1]
    sections.insert(0, _table('回踩批次 · 最近五日', ['观察日', '阶段可核', '可入组', '回踩', '同行正/可核'], [
        [b['day'], f"{b['known']}/{b['universe']}", b['eligible'], len(b['hits']),
         f"{sum(bool(h['flags']['同行']) for h in b['hits'])}/{sum(h['median'] is not None for h in b['hits'])}"]
        for b in batches[-5:][::-1]],
        '历史取最近60个市场日的当日主板快照或逐日非ST档，后者不能核实全部退市整理期。阶段需21日连续，入组需近40日内至少30笔且最近22日连续。行业取此前一年内历史截面。前向只认次日竞价前封存的收盘快照。'))
    evidence = {}
    if latest['day'] == str(stop):
        for hit in latest['hits']:
            mid = hit['median']
            peers = (f"{latest['sector_source']} {hit['sector']} 类，剔除自身后 {len(hit['peers'])} 只同行，中位数 {mid:+.2%}"
                     if mid is not None else '同行样本不足')
            net = '、'.join(f'{k}净额 {v/1e8:+.2f} 亿' for k,v in hit['net'].items()) or '资金缺档'
            fit = f"{hit['fit20']:.2f}" if hit['fit20'] is not None else '待核'
            evidence[hit['code']] = f"{peers}。{net}。20 日斜率 {hit['slope20']:+.2%}，R² {fit}。"
    return dict(summary=f"可核至{latest['day']}，{'，'.join(counts)}。价格守住与模拟盈利分别核对。", sections=sections, evidence=evidence)
