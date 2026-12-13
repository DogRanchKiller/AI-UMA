"""明日候选：把四张名单按固定的几条量价、资金、位置条件逐只核对，收成一张第二天的短名单。

为什么是规则透镜而不是模型：12-08 的体检显示四张名单整体没有明显好过随机，规则实验里也没有
一组通过。所以这里不加权、不拟合、不让模型写理由，只把「哪些数对得上」摆出来，并把分歧和
没取到的数一起写清楚。口径和阈值见 docs/明日候选-口径.md，改动要先问用户。

名单来自当晚复盘，记下实际出过的候选，事后直接对照 track 的跟踪结果。
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime, time

import pandas as pd

from . import board, exchange_calendar, paths, rules, sources

# 阈值集中在一处：改这里要先改 docs/明日候选-口径.md，并且只是先验，不按样本调
CFG = {
    'net_ratio': 0.05,        # 主力净额 / 成交额
    'amount': 2e8,            # 成交额（元）
    'hi60': -15.0,            # 距 60 日高（%），0 = 新高
    'vol_low': 1.0,           # 量比 1.0–3.0
    'vol_high': 3.0,
    'r20': 50.0,              # 近 20 日涨幅上限（%）
    'r20_ladder': 80.0,       # 连板放宽到 80%
    'first_seal': '14:00',    # 首次封板早于此
    'seal_ratio': 0.10,       # 封单 / 成交额
    'seal_abs': 3e7,          # 或封单额（元）
    'breaks': 1,              # 最多开板次数
    'risk_boards': 5,         # 连板到几板算风险
    'risk_r20': 80.0,         # 近 20 日涨幅到几成算风险
    'pool_zt': 30,            # 涨停家数下限
    'zb_rate': 0.35,          # 炸板率上限
    'pullback_vol': 0.8,      # 回调缩量：量 / 5 日均量
    'pullback_dd': -15.0,     # 回调回撤不低于
    'breakout_vol': 1.5,      # 突破放量
    'breakout_wick': 1.03,    # 上影不超过实体 3%
    'top': 8,                 # 短名单最多几只
    'few': 3,                 # 少于几只写「今天没有足够的候选」
    'window': 240,            # 环境分位用近一年
    'min_days': 10,           # 跟踪样本少于这么多天只列数不下结论
}

LABELS = {'ladder': '连板', 'first': '首板', 'pullback': '涨停后回调', 'breakout': '放量突破'}
# 理由里用的短名字：表格一行放得下，值还是核对表里的那个值
SHORT = {'主力净额占成交额': '主力占比', '近 3 日主力净额': '3 日净额', '成交额': '成交额',
         '距 60 日高': '距 60 日高', '量比（5 日 / 20 日）': '量比', '近 20 日涨幅': '20 日涨幅',
         '首次封板时间': '首封', '封单强度': '封单', '开板次数': '开板', '均线多头': '均线',
         '仍在 10 日线上': '10 日线', '缩量回落': '缩量', '回撤幅度': '回撤',
         '收盘在 20 日线上': '20 日线', '创 20 日新高': '20 日新高', '放量': '放量',
         '没有长上影': '上影'}
# 理由按这个顺序挑：先资金，再位置，最后形态；每项都带核对表里的那个数
REASON_ORDER = ('主力净额占成交额', '成交额', '首次封板时间', '封单强度', '创 20 日新高', '放量',
                '缩量回落', '回撤幅度', '近 20 日涨幅', '距 60 日高', '量比（5 日 / 20 日）', '开板次数')
ORDER = ('ladder', 'first', 'pullback', 'breakout')


def _f(v):
    """NaN、None、空串都当没取到。"""
    if v is None or isinstance(v, str):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else x


def _pct(v, digits=1):
    return '—' if v is None else f'{v:+.{digits}f}%' if v else f'{v:.{digits}f}%'


def _yi(v):
    """元 → 亿/万，和 report 里一个写法。"""
    if v is None:
        return '—'
    return f'{v / 1e8:.1f}亿' if abs(v) >= 1e8 else f'{v / 1e4:.0f}万'


def _ratio(net, amount):
    """净额 / 成交额；任一没取到就是 None。"""
    n, a = _f(net), _f(amount)
    return None if n is None or not a else n / a


def _cnt(v):
    """家数这类不带正负号的数。"""
    return '—' if v is None else f'{v:.0f}'


def _check(group, name, ok, value, why):
    """一项核对。ok 是 True/False/None（没取到），value 是原文给人看的数。"""
    return {'g': group, 'k': name, 'ok': ok, 'v': value, 'why': why}


def _flow_snapshot(day, summary):
    folder = paths.day_dir(day)
    if not (folder / 'market.csv').is_file():
        return '', {}
    try:
        df = pd.read_csv(folder / 'market.csv', usecols=['code', 'net_main', 'trade_date'])
        label = sources.saved_source(folder, df)
    except (OSError, ValueError):
        return sources.SOURCE_PENDING, {}
    kind = sources.source_kind(label)
    if kind not in sources.FLOW_NAMES:
        return label, {}
    if sources.FLOW_NAMES[kind] != (summary.get('flow_source') or '东财') or summary.get('day', str(day)) != str(day):
        return sources.SOURCE_PENDING, {}
    valid = df['trade_date'].eq(str(day)) & ~df.code.duplicated(keep=False)
    return label, sources.flow_values(df[valid].set_index('code'), kind).dropna().to_dict()


def _net3(day, summary, current=None):
    """只汇总连续三天的东财快照；新浪净额只供同日个股比较。"""
    frames = []
    try:
        for i in range(3):
            folder = paths.day_dir(day)
            if i:
                summary = json.loads((folder / 'summary.json').read_text(encoding='utf-8'))
            label, values = current if not i and current is not None else _flow_snapshot(day, summary)
            if sources.source_kind(label) != '东财' or not values:
                return {}
            frames.append(pd.Series(values, dtype=float))
            if i < 2:
                prior = summary.get('previous_day')
                if not prior or prior >= str(day):
                    return {}
                day = prior
    except (OSError, ValueError, KeyError):
        return {}
    return pd.concat(frames, axis=1).sum(axis=1, min_count=3).dropna().to_dict()


def _last(line):
    return _f(line[-1]) if line else None


def _checks(key: str, r: dict, card: dict, net3) -> list[dict]:
    """10 项：6 项通用（资金 3、位置 3）+ 4 项按名单自己的定义。"""
    out = []
    close, amount = _f(r.get('close')), _f(r.get('amount'))
    net = _f(r.get('net_main'))
    ratio = None if net is None or not amount else net / amount
    out.append(_check('资金', '主力净额占成交额', None if ratio is None else ratio >= CFG['net_ratio'],
                      '—' if ratio is None else f'{ratio:.1%}',
                      f'≥ {CFG["net_ratio"]:.0%}，且为正'))
    out.append(_check('资金', '近 3 日主力净额', None if net3 is None else net3 > 0, _yi(net3), '合计为正'))
    out.append(_check('资金', '成交额', None if amount is None else amount >= CFG['amount'], _yi(amount),
                      f'≥ {_yi(CFG["amount"])}'))
    desc = card.get('desc') or {}
    hi60 = desc.get('hi60')
    out.append(_check('位置', '距 60 日高', None if hi60 is None else hi60 >= CFG['hi60'], _pct(hi60),
                      f'回撤不超过 {abs(CFG["hi60"]):.0f}%'))
    vol = desc.get('vol')
    out.append(_check('位置', '量比（5 日 / 20 日）', None if vol is None else CFG['vol_low'] <= vol <= CFG['vol_high'],
                      '—' if vol is None else f'{vol:.2f}', f'{CFG["vol_low"]:.1f}–{CFG["vol_high"]:.1f}'))
    r20 = desc.get('r20')
    cap = CFG['r20_ladder'] if key == 'ladder' else CFG['r20']
    out.append(_check('位置', '近 20 日涨幅', None if r20 is None else r20 <= cap, _pct(r20), f'≤ {cap:.0f}%'))
    ma5, ma10, ma20 = _last(card.get('ma5')), _last(card.get('ma10')), _last(card.get('ma20'))
    ohlc = {k: card.get(k) or [] for k in 'ohlc'}
    if key == 'pullback':
        gap = _f(r.get('ma10_gap'))
        out.append(_check('形态', '仍在 10 日线上', None if gap is None else gap >= 0, _pct(gap), '≥ 0'))
        vx = _f(r.get('vol_x'))
        out.append(_check('形态', '缩量回落', None if vx is None else vx <= CFG['pullback_vol'],
                          '—' if vx is None else f'{vx:.2f}', f'≤ {CFG["pullback_vol"]:.1f} 倍 5 日均量'))
        dd = _f(r.get('drawdown'))
        out.append(_check('形态', '回撤幅度', None if dd is None else dd >= CFG['pullback_dd'], _pct(dd),
                          f'不超过 {abs(CFG["pullback_dd"]):.0f}%'))
        out.append(_check('形态', '收盘在 20 日线上', None if not (close and ma20) else close > ma20,
                          '—' if not (close and ma20) else f'{close:.2f} / {ma20:.2f}', '收盘 > MA20'))
    elif key == 'breakout':
        c = ohlc['c']
        hi20 = max(c[-21:-1]) if len(c) >= 21 else None
        out.append(_check('形态', '创 20 日新高', None if hi20 is None or close is None else close > hi20,
                          '—' if hi20 is None else f'{close:.2f} / {hi20:.2f}', '收盘高于前 20 日最高收盘'))
        vx = _f(r.get('vol_x'))
        out.append(_check('形态', '放量', None if vx is None else vx >= CFG['breakout_vol'],
                          '—' if vx is None else f'{vx:.2f}', f'≥ {CFG["breakout_vol"]:.1f} 倍 5 日均量'))
        o, h, c1 = (_last(ohlc[k]) for k in 'ohc')
        body = max(o or 0, c1 or 0) or None
        wick = None if not (h and body) else h / body
        out.append(_check('形态', '没有长上影', None if wick is None else wick <= CFG['breakout_wick'],
                          '—' if wick is None else f'{wick - 1:.1%}', f'最高价比开、收较高者高出 ≤ {CFG["breakout_wick"] - 1:.0%}'))
        out.append(_check('形态', '均线多头', None if not (close and ma5 and ma10) else close > ma5 > ma10,
                          '—' if not (close and ma5 and ma10) else f'{close:.2f} / {ma5:.2f} / {ma10:.2f}',
                          '收盘 > MA5 > MA10'))
    else:
        seal = r.get('first_seal')
        out.append(_check('涨停质量', '首次封板时间', None if not isinstance(seal, str) or not seal else seal <= CFG['first_seal'],
                          seal if isinstance(seal, str) and seal else '—', f'不晚于 {CFG["first_seal"]}'))
        fund = _f(r.get('seal_fund'))
        sr = None if fund is None or not amount else fund / amount
        out.append(_check('涨停质量', '封单强度', None if sr is None else (sr >= CFG['seal_ratio'] or fund >= CFG['seal_abs']),
                          '—' if sr is None else f'{sr:.0%} / {_yi(fund)}',
                          f'≥ {CFG["seal_ratio"]:.0%} 或 ≥ {_yi(CFG["seal_abs"])}'))
        br = _f(r.get('breaks'))
        out.append(_check('涨停质量', '开板次数', None if br is None else br <= CFG['breaks'],
                          '—' if br is None else f'{br:.0f} 次', f'≤ {CFG["breaks"]} 次'))
        out.append(_check('位置', '均线多头', None if not (close and ma5 and ma10) else close > ma5 > ma10,
                          '—' if not (close and ma5 and ma10) else f'{close:.2f} / {ma5:.2f} / {ma10:.2f}',
                          '收盘 > MA5 > MA10'))
    return out


def _risks(r: dict, card: dict, key: str) -> list[dict]:
    """4 项风险：命中只降级，不删，让人看见它。"""
    out = []
    o, h, l, c = (_last((card.get(k) or [])) for k in 'ohlc')
    one = None if not (o and h and l and c) else (o == h == l == c and bool((card.get('zt') or [False])[-1]))
    out.append({'k': '一字板', 'hit': one, 'note': '今日开、高、低、收均为涨停价'})
    boards = _f(r.get('boards'))
    out.append({'k': f'连板 ≥ {CFG["risk_boards"]}',
                'hit': None if boards is None else boards >= CFG['risk_boards'],
                'note': '位置高，接力风险大'})
    r20 = (card.get('desc') or {}).get('r20')
    out.append({'k': f'近 20 日涨幅 ≥ {CFG["risk_r20"]:.0f}%',
                'hit': None if r20 is None else r20 >= CFG['risk_r20'], 'note': '短期已经涨过一段'})
    missing = []
    if _f(r.get('net_main')) is None:
        missing.append('主力净额')
    if not card.get('c'):
        missing.append('当日日线')
    if key in ('first', 'ladder'):
        if _f(r.get('seal_fund')) is None:
            missing.append('封单')
        if not isinstance(r.get('first_seal'), str) or not r['first_seal']:
            missing.append('首封时间')
    out.append({'k': '数据不全', 'hit': bool(missing), 'note': ('缺 ' + '、'.join(missing)) if missing else ''})
    return out


def next_weekday(day: date) -> date | None:
    """按已核对的交易所休市公告顺延；未覆盖时不猜目标日。"""
    return exchange_calendar.next_session(day)


def _reason(item: dict) -> str:
    """入选理由：只抄核对表里对上那几项的名字和数，不编故事。"""
    ok = {c['k']: c for c in item['checks'] if c['ok']}
    if not ok:
        return '没有符合项'
    keys = [k for k in REASON_ORDER if k in ok] + [k for k in ok if k not in REASON_ORDER]
    return ' · '.join(f'{SHORT.get(k, k)} {ok[k]["v"]}' for k in keys[:4])


def _pctile(values: list, v) -> int | None:
    xs = [x for x in values if x is not None]
    if not xs or v is None:
        return None
    return int(round(100 * sum(1 for x in xs if x <= v) / len(xs)))


def _env(day: date, summary: dict, rows: list[dict]) -> dict:
    window = [r for r in rows if r['day'] <= str(day)][-CFG['window']:]
    zt, zb_rate = _f(summary.get('zt')), _f(summary.get('zb_rate'))
    gates = [
        {'k': '情绪档位', 'v': summary.get('mood') or '—',
         'ok': {'偏强': True, '一般': True, '偏弱': False}.get(summary.get('mood')), 'why': '偏强或一般'},
        {'k': '涨停家数', 'v': '—' if zt is None else f'{zt:.0f} 家',
         'ok': None if zt is None else zt >= CFG['pool_zt'], 'why': f'≥ {CFG["pool_zt"]} 家'},
        {'k': '炸板率', 'v': '—' if zb_rate is None else f'{zb_rate:.0%}',
         'ok': None if zb_rate is None else zb_rate <= CFG['zb_rate'], 'why': f'≤ {CFG["zb_rate"]:.0%}'},
    ]
    ok = all(g['ok'] is True for g in gates)
    texts = []
    for gate in gates:
        if gate['ok'] is False:
            texts.append(f'{gate["k"]}未达标（{gate["v"]}）')
        elif gate['ok'] is None:
            texts.append(f'{gate["k"]}没取到')
    mood_rank = _pctile([r.get('zt') for r in window], zt)
    return {'gates': gates, 'ok': ok, 'warn': '；'.join(texts),
            'zt_rank': mood_rank, 'days': len(window),
            'hist': [{'k': '涨停家数', 'v': _cnt(zt), 'rank': _pctile([r.get('zt') for r in window], zt)},
                     {'k': '跌停家数', 'v': _cnt(_f(summary.get('dt'))),
                      'rank': _pctile([r.get('dt') for r in window], _f(summary.get('dt')))},
                     {'k': '炸板率', 'v': '—' if zb_rate is None else f'{zb_rate:.0%}', 'rank': _pctile([r.get('zb_rate') for r in window], zb_rate)},
                     {'k': '昨涨停平均溢价', 'v': _pct(_f(summary.get('y_zt_avg'))),
                      'rank': _pctile([r.get('y_zt_avg') for r in window], _f(summary.get('y_zt_avg')))}]}


def _ranked(lists, cards, current, net3):
    """按原口径核对、去重和排序。展示层离线对照也走同一入口，不调整正式条数。"""
    seen = {}
    for key in ORDER:
        frame = lists.get(key)
        if frame is None or not len(frame):
            continue
        for r in frame.to_dict('records'):
            code = str(r.get('code') or '')
            name = r.get('name')
            if not board.is_main(code) or not isinstance(name, str) or not board.tradable_name(name):
                continue
            if code in seen:
                if key not in seen[code]['lists']:
                    seen[code]['lists'].append(key)
                continue
            close = _f(r.get('close'))
            if close is None or close <= 0:
                continue        # 停牌或缺行情的不进候选
            card = cards.get(code) or {}
            if card.get('stale'):
                card = {}
            net = current[1].get(code)
            old = _f(r.get('net_main'))
            if net is not None and old is not None and not math.isclose(net, old, abs_tol=.01):
                raise ValueError('收盘资金与名单不是同一批，待重算')
            r['net_main'] = net if old is not None else None
            checks = _checks(key, r, card, net3.get(code))
            risks = _risks(r, card, key)
            item = {
                'code': code, 'name': r.get('name') or code, 'lists': [key],
                'close': close, 'pct': _f(r.get('pct')), 'boards': _f(r.get('boards')),
                'turnover': _f(r.get('turnover')), 'amount': _f(r.get('amount')),
                'net_main': _f(r.get('net_main')), 'seal_fund': _f(r.get('seal_fund')),
                'net_ratio': _ratio(r.get('net_main'), r.get('amount')),
                'checks': checks, 'risks': risks, 'limit': board.limit_up(close),
                'dip': float(rules.dip_levels(close)[0]),
                'pass_n': sum(1 for c in checks if c['ok'] is True),
                'fail_n': sum(1 for c in checks if c['ok'] is False),
                'none_n': sum(1 for c in checks if c['ok'] is None),
                'risk_n': sum(1 for x in risks if x['hit']),
                'card': card,
            }
            item['reason'] = _reason(item)
            seen[code] = item
    items = list(seen.values())
    for item in items:
        item['list_label'] = '·'.join(LABELS[k] for k in item['lists'])
    items.sort(key=lambda x: (-x['pass_n'], x['risk_n'], x['none_n'],
                              -x['net_ratio'] if x['net_ratio'] is not None else math.inf,
                              -(x['seal_fund'] or 0), x['code']))
    return items


def build(day, summary: dict, lists: dict, cards: dict, review=None, rows=(), generated=None, tracking=None,
          market_days=None) -> dict:
    """出一天的短名单。lists 是 process_day 里那四张表，cards 是 trend.cards，review 是 track.review_summary。"""
    day = date.fromisoformat(str(day)) if not isinstance(day, date) else day
    generated = generated or datetime.now()
    target = next_weekday(day)
    current = _flow_snapshot(day, summary)
    net3 = _net3(day, summary, current)
    items = _ranked(lists, cards, current, net3)
    top = [x for x in items if x['pass_n']][:CFG['top']]
    env = _env(day, summary, list(rows) or [])
    return {
        'day': day.isoformat(),
        'target': target.isoformat() if target else '', 'made': generated.strftime('%Y-%m-%d %H:%M'),
        'forward': target is not None and exchange_calendar.is_session(day) is True
                   and datetime.combine(day, time(15)) <= generated < datetime.combine(target, time(9, 15)),
        'mood': summary.get('mood') or '',
        'env': env, 'items': top,
        'count': {'all': len(items), 'top': len(top)},
        'track': _track(review), 'ledger': ledger_stats(day, tracking, market_days, summary.get('missing_bar_days', ())),
        'source': current[0] or '未记录',
        'zt_source': (summary.get('pool_source') or {}).get('zt') or '未记录',
        'pool_missing': summary.get('pool_missing') or [],
        'not_enough': len(top) < CFG['few'],
        'note': '理由只有量价、资金和位置，没有公告和新闻；不是买入信号，也不承诺收益。',
    }



def _track(review) -> dict:
    """直接摊开复盘页用的那张汇总表，不另算一套。"""
    if review is None or not len(review):
        return {'rows': [], 'signal_days': 0}
    rows = []
    for r in review.to_dict('records'):
        rows.append({'list': r.get('list'), 'label': LABELS.get(r.get('list'), '随机对照'),
                     'days': _f(r.get('days')), 'n': _f(r.get('n')), 'rule': _f(r.get('rule')),
                     'win': _f(r.get('win')), 'diff': _f(r.get('difference'))})
    return {'rows': rows, 'signal_days': int(review.attrs.get('signal_days') or 0)}


def ledger_stats(day, tracking, market_days=None, missing=()) -> dict:
    """只认当晚保存的代码。用发布日已截断的跟踪结果，避免自行顺延买点或重复计数。"""
    outcomes = {} if tracking is None else {(r.date, r.code): r for r in tracking.itertuples()}
    calendar = sorted(d for d in (market_days or []) if d <= str(day))
    rows = []
    for path in sorted((paths.DATA / 'recs').glob('????-??-??.json')):
        if path.stem >= str(day):
            continue
        rec = json.loads(path.read_text(encoding='utf-8'))
        if not rec.get('forward'):
            continue
        future = [d for d in calendar if d > path.stem][:3]
        valid = 3
        if market_days is not None:
            valid = len(future) if future and future[0] == rec['target'] else 0
            for i, d in enumerate(future):
                if any(path.stem < gap <= d for gap in missing):
                    valid = min(i, valid)
                    break
        for it in rec['items']:
            r = outcomes.get((path.stem, it['code'])) if valid else None
            bought = r is not None and r.buy == 1
            row = dict(ref=path.stem, code=it['code'], name=it['name'], list=it['list_label'],
                       blocked=r is not None and r.buy == 0)
            for i, col in enumerate(('day1', 'd2', 'd3')):
                value = _f(getattr(r, col)) if bought and i < valid else None
                row[col] = None if value is None else round(100 * value, 2)
            rows.append(row)
    days = len({r['ref'] for r in rows if r['day1'] is not None})
    return dict(days=days, n=len(rows), blocked=sum(r['blocked'] for r in rows), rows=rows[-24:],
                enough=days >= CFG['min_days'])
