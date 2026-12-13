"""人机独立选股：先锁机器，收齐当批下载再封存双方。网页只拿到承诺值，揭晓前不读机器名单。"""
from __future__ import annotations

import hashlib
import json
import math
import secrets
from collections import Counter
from datetime import datetime
from statistics import fmean

import pandas as pd

from . import board, paths, user_picks
from .user_picks import BJ, ORDER, TITLES

RULE = '分组资金占比 v1'
HORIZONS = ('day1', 'd2', 'd3')
STATUS = {'waiting': '等我锁定', 'absent': '我未交', 'unsealed': '机器未锁定', 'late': '迟交',
          'mismatch': '资料版本不符', 'invalid': '封存校验失败', 'ready': '等电脑揭晓',
          'empty': '有一方空选', 'pending': '待结算', 'missing': '缺行情或待顺延', 'paired': '已结算'}


def _folder(day):
    return paths.DATA / 'user_picks' / 'duel' / day


def _digest(value):
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode()).hexdigest()


def _read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _freeze(path, obj):
    # 不覆盖已经揭晓的那一份；浏览器再锁、清草稿、换设备都不能换掉它。
    with path.open('x', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, allow_nan=False)


def _choose(rows: dict) -> dict:
    """四类各自选一只。只用名单上的当日数，不看公开候选、用户草稿、持仓或事后收益。"""
    chosen, seen = {}, set()
    for group in ORDER:
        eligible = []
        for r in rows[group]:
            code = r['code']
            if code in seen:
                continue
            seen.add(code)
            if not board.is_main(code) or not r.get('name') or not board.tradable_name(r['name']):
                continue
            if any((r.get(k) or 0) <= 0 for k in ('close', 'amount', 'net_main')):
                continue
            if r.get('net_pm') is not None and r['net_pm'] < 0:
                continue
            ratio = r['net_main'] / r['amount']
            eligible.append((-ratio, -r['net_main'], code, r))
        if eligible:
            neg, _, code, r = min(eligible)
            pm = '下午未净流出' if r.get('net_pm') is not None else '缺分时段资金'
            chosen[code] = f'{TITLES[group]} · 主力净额占成交额 {-neg:.2%}，{pm}'
    return chosen


def prepare(summary, lists, seals, cards, advice, recent, now=None):
    """出最新复盘时调用。修订资料另封一份，旧网页的锁定不能配到新资料。"""
    from .daily import _write_text
    from .web import _clean

    now = now or datetime.now(BJ)
    day = summary['day']
    folder = _folder(day)
    active, pair = folder / 'current.json', folder / 'pair.json'
    if pair.exists():
        return {'revealed': True}
    if not datetime.fromisoformat(day + 'T15:00:00+08:00') <= now < user_picks._cutoff(day, []):
        return None
    rows = {k: _clean(lists[k].sort_values('code').to_dict('records')) for k in ORDER}
    uni = user_picks.universe(lists)
    codes = {c for group in uni.values() for c in group}
    quotes = {c: [seals.get(c), cards.get(c), (advice or {}).get('stocks', {}).get(c)] for c in codes}
    packet = _digest(_clean(dict(summary=summary, lists=rows, quotes=quotes)))
    if active.exists():
        previous = _read(active)
        if previous['packet'] == packet:
            return previous
    auto = user_picks.auto_version(summary, recent, advice)
    # 留下整张输入表和承诺值，不把胜出的代码单独写进文件。揭晓后按当时的结果核验，规则升级不重选。
    seed = dict(day=day, packet=packet, universe=user_picks.universe_id(uni), rule=RULE, rows=rows,
                at=now.isoformat(timespec='seconds'), salt=secrets.token_hex(16), plans=auto['plans'])
    public = dict(packet=packet, commit=_digest([seed, _choose(rows)]), at=seed['at'])
    folder.mkdir(parents=True, exist_ok=True)
    _freeze(folder / (public['commit'] + '.json'), seed)
    _write_text(json.dumps(public), active)
    return public


def _rounds(now):
    """只处理明确带独立选股标记的下载；老预案不参赛。未揭晓时仅使用公开摘要。"""
    by_day = {}
    for r in user_picks.receipts():
        if 'duel' in r:
            by_day.setdefault(r['day'], []).append(r)
    calendar = sorted(p.name for p in paths.DAILY.glob('????-??-??') if p.is_dir()
                      and any((p / file).exists() for file in ('summary.json', 'auction.csv')))
    days = set(by_day) | {p.parent.name for p in _folder('').glob('????-??-??/current.json')}
    for day in sorted(days, reverse=True):
        folder = _folder(day)
        active, pair = folder / 'current.json', folder / 'pair.json'
        locks = by_day.get(day, [])
        cutoff = user_picks._cutoff(day, calendar)
        night = dict(day=day, status='waiting', cutoff=cutoff.isoformat(), submissions=len(locks))
        chosen = None
        try:
            if pair.exists():
                fixed = _read(pair)
                night.update(revealed_at=fixed['revealed_at'], extra=len(locks) - fixed['submissions'])
                lock = next(r for r in locks if r['sha256'] == fixed['receipt'])
                if _digest(lock) != fixed['human']:
                    raise ValueError('人工定稿和回执对不上')
                public = fixed['seal']
                chosen = fixed['chosen']
            elif active.exists():
                public = _read(active)
                timely = [r for r in locks if datetime.fromisoformat(r['locked_at']) < cutoff]
                lock = max(reversed(timely), key=lambda r: r['locked_at'], default=None)
            else:
                night['status'] = 'unsealed'
                yield night, None, None, None
                continue
            night['machine_at'] = public['at']
            if not lock:
                night['status'] = 'late' if locks else 'absent' if now >= cutoff else 'waiting'
            elif lock['duel'] != public or lock['locked_at'] < public['at']:
                night['status'] = 'mismatch'
            elif datetime.fromisoformat(lock['locked_at']) >= cutoff or datetime.fromisoformat(public['at']) >= cutoff:
                night['status'] = 'late'
            elif datetime.fromisoformat(lock['locked_at']) <= now:
                night.update(status='ready', human_at=lock['locked_at'])
        except (OSError, ValueError, KeyError, StopIteration):
            night['status'] = 'invalid'
        if night['status'] == 'ready':
            yield night, public, lock, chosen
        else:
            yield night, None, None, None


def _verified(day, public, lock, chosen=None):
    """承诺值来自人工锁定时的页面，不能只信机器档案自己写的版本号。"""
    seed = _read(_folder(day) / (public['commit'] + '.json'))
    if chosen is None:
        chosen = _choose(seed['rows'])
    if (_digest([seed, chosen]) != public['commit'] or seed['day'] != day or seed['at'] != public['at']
            or seed['packet'] != public['packet'] or seed['universe'] != lock['universe']['id']):
        raise ValueError('机器封存和下载文件对不上')
    names = {r['code']: r.get('name') or r['code'] for group in seed['rows'].values() for r in group}
    return dict(rule=seed['rule'], names=names, picks=list(chosen), plans=seed['plans'], reasons=chosen)


def reveal(log, now=None):
    """整批收完才选稿。先落盘，再允许历史页呈现双方名单。"""
    now = now or datetime.now(BJ)
    count = 0
    for night, public, lock, _ in _rounds(now):
        if not lock or 'revealed_at' in night:
            continue
        day = night['day']
        try:
            machine = _verified(day, public, lock)
            pair = dict(seal=public, receipt=lock['sha256'], human=_digest(lock), chosen=machine['reasons'],
                        submissions=night['submissions'],
                        revealed_at=now.isoformat(timespec='seconds'))
            _freeze(_folder(day) / 'pair.json', pair)
            count += 1
        except (OSError, ValueError, KeyError) as exc:
            log(f'{day} 人机选股未揭晓：{exc}')
    return count


def _result(row, horizon):
    if row is not None and row.buy == 0 and '涨停' in str(row.exit):
        return 0.0
    v = getattr(row, horizon, None)
    return float(v) if row is not None and row.buy == 1 and pd.notna(v) and math.isfinite(v) else None


def _match(night, machine, lock, rows, settled):
    mine, other = lock['picks'], machine['picks']
    stocks = []
    for code in dict.fromkeys(mine + other):
        row = rows.get((night['day'], code))
        group = 'both' if code in mine and code in other else 'mine' if code in mine else 'machine'
        stocks.append(dict(code=code, name=machine['names'][code], group=group, reason=machine['reasons'].get(code),
                           plan=lock['plans'].get(code), auto=machine['plans'].get(code) if code in other else None,
                           cash=row is not None and row.buy == 0 and '涨停' in str(row.exit),
                           **{k: _result(row, k) for k in HORIZONS}))
    night.update(stocks=stocks, mine=len(mine), machine=len(other), rule=machine['rule'], scores={})
    if not mine or not other:
        night['status'] = 'empty'
        return
    for k in HORIZONS:
        if any(s[k] is None for s in stocks):
            continue
        scores = {}
        for side in ('mine', 'machine'):
            values = [s[k] for s in stocks if s['group'] in ('both', side)]
            scores[side] = dict(mean=fmean(values), n=len(values), wins=sum(v > 0 for v in values))
        scores['diff'] = round(scores['mine']['mean'] - scores['machine']['mean'], 12)
        night['scores'][k] = scores
    night['status'] = 'paired' if 'd2' in night['scores'] else 'missing' if settled else 'pending'


def _stats(nights, horizon):
    scores = [n['scores'][horizon] for n in nights if horizon in n.get('scores', {})]
    out = {'count': len(scores)}
    if not scores:
        return out
    for side, sign in (('mine', 1), ('machine', -1)):
        n = sum(s[side]['n'] for s in scores)
        wins = sum(s[side]['wins'] for s in scores)
        out[side] = dict(n=n, wins=wins, win_rate=wins / n, mean=fmean(s[side]['mean'] for s in scores),
                         ahead=sum(s['diff'] * sign > 0 for s in scores))
    out['ties'] = sum(s['diff'] == 0 for s in scores)
    out['diff'] = fmean(s['diff'] for s in scores)
    return out


def review(track=None, now=None):
    now = now or datetime.now(BJ)
    rounds = list(_rounds(now))
    if not rounds:
        return None
    if track is None:
        track = (pd.read_csv(paths.TRACK, encoding='utf-8-sig', dtype={'date': str, 'code': str})
                 if paths.TRACK.is_file() else pd.DataFrame())
    rows = {(r.date, r.code): r for r in track.drop_duplicates(['date', 'code']).itertuples()} if len(track) else {}
    days = sorted(p.parent.name for p in paths.DAILY.glob('????-??-??/summary.json'))
    nights = []
    for night, public, lock, chosen in rounds:
        nights.append(night)
        if not lock:
            continue
        try:
            machine = _verified(night['day'], public, lock, chosen)
            if 'revealed_at' in night:
                _match(night, machine, lock, rows, len(days) >= 2 and days[-2] > night['day'])
        except (OSError, ValueError, KeyError):
            night['status'] = 'invalid'
    return dict(nights=nights, counts=Counter(n['status'] for n in nights),
                **{k: _stats(nights, k) for k in HORIZONS})
