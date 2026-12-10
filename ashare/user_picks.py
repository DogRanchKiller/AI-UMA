"""我的挑选：复盘页「锁定今晚所选」下载的文件，盘后收进本机，之后按日线对账。

只描述挑的票后来怎么样，不进名单排序、复盘正文、竞价、点评和模拟账户。
data/user_picks/files/ 原样留下载的文件，receipts.jsonl 每收一个记一行（校验过的内容），都不进私库备份。
只有 paths.DATA 是项目的 data 目录时才去动真的下载文件夹，测试改了 paths.DATA 就碰不到。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import pandas as pd

from . import paths

ORDER = ('ladder', 'first', 'pullback', 'breakout')     # 一只票在几张名单里时归到靠前的那张（和 web.TAGS 同序）
TITLES = {'ladder': '连板', 'first': '首板', 'pullback': '回调', 'breakout': '突破'}
# 「明天市场」：键 → (名字, summary.json 的字段, 差多少以内算持平, 单位)；容差照 vibe-astock 的「明日验证」
MARKET = {'zt': ('涨停家数', 'zt', 5, '家'), 'top': ('最高板', 'top_boards', .5, '板'),
          'zb_rate': ('炸板率', 'zb_rate', .05, '%'), 'promote': ('1 进 2', 'y_first_promote', .05, '%')}
CALLS = {'up': '升', 'flat': '平', 'down': '降'}
FILE = re.compile(r'ashare-picks-\d{4}-\d\d-\d\d-\d{6}(?: ?\(\d+\))?\.json')   # 浏览器重名时会加「 (1)」
CODE = re.compile(r'(?:sh|sz)\d{6}')
BJ = timezone(timedelta(hours=8))
MIN_NIGHTS, MIN_PICKS = 20, 50     # 能比的晚和已结算的票满这么多，才显示「挑的比同类没挑的」平均差
BASE_DAYS, BASE_MIN = 60, 12        # 「明天市场」的常见程度：近 60 个交易日里至少 12 对相邻日才给
MAX_BYTES = 256 * 1024


def universe(lists: dict) -> dict:
    """当晚四张名单的代码（含折叠的行），锁定文件和网页都带着它。"""
    return {k: list(dict.fromkeys(lists[k]['code'])) for k in ORDER if lists.get(k) is not None and len(lists[k])}


def universe_id(u: dict) -> str:
    text = '\n'.join(sorted(f'{k}:{c}' for k, codes in u.items() for c in codes))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _root() -> Path:
    return paths.DATA / 'user_picks'


def _day_universe(day: str) -> dict | None:
    path = paths.day_dir(day) / 'picks.csv'
    if not path.is_file():
        return None
    df = pd.read_csv(path, usecols=['list', 'code'], dtype=str)
    return {k: list(dict.fromkeys(df.loc[df['list'].eq(k), 'code'])) for k in ORDER if df['list'].eq(k).any()}


def _downloads() -> Path | None:
    if paths.DATA != paths.ROOT / 'data':
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders') as key:
            return Path(os.path.expandvars(winreg.QueryValueEx(key, '{374DE290-123F-4565-9164-39C4925E467B}')[0]))
    except (ImportError, OSError):
        return Path.home() / 'Downloads'


def _parse(raw: bytes, received: datetime) -> dict:
    """校验下载的文件（网页生成，但用户能改，算外来的），返回整理过的内容；不对就 ValueError，说原因。"""
    if len(raw) > MAX_BYTES:
        raise ValueError('文件太大')
    try:
        rec = json.loads(raw.decode('utf-8-sig'))
    except ValueError:
        raise ValueError('不是有效的 JSON') from None
    if not isinstance(rec, dict) or rec.get('kind') != 'ashare-picks' or rec.get('schema') != 1:
        raise ValueError('不是「锁定今晚所选」的文件')
    day = rec.get('day')
    try:
        signal = date.fromisoformat(day) if isinstance(day, str) and len(day) == 10 else None
    except ValueError:
        signal = None
    if signal is None:
        raise ValueError('信号日格式不对')
    uni = rec.get('universe')
    lists = uni.get('lists') if isinstance(uni, dict) else None
    if (not isinstance(lists, dict) or not set(lists) <= set(ORDER)
            or not all(isinstance(v, list) and all(isinstance(c, str) and CODE.fullmatch(c) for c in v)
                       for v in lists.values())):
        raise ValueError('名单格式不对')
    if uni.get('id') != universe_id(lists):
        raise ValueError('名单和版本号对不上，文件可能被改过')
    codes = {c for v in lists.values() for c in v}
    picks = rec.get('picks')
    if (not isinstance(picks, list) or len(set(map(str, picks))) != len(picks)
            or not all(isinstance(c, str) and c in codes for c in picks)):
        raise ValueError('挑的票不在这晚的名单里')
    if rec.get('none') is not (not picks):
        raise ValueError('「今晚不挑」和挑的票对不上')
    market = rec.get('market')
    if not isinstance(market, dict) or not set(market) <= set(MARKET) or not all(v in CALLS for v in market.values()):
        raise ValueError('「明天市场」格式不对')
    note = rec.get('note', '')
    if not isinstance(note, str) or len(note) > 1000:
        raise ValueError('备注格式不对或太长')
    try:
        locked = datetime.fromisoformat(rec.get('locked_at'))
    except (TypeError, ValueError):
        raise ValueError('锁定时间格式不对') from None
    if locked.tzinfo is None:
        raise ValueError('锁定时间没带时区')
    locked = locked.astimezone(BJ)
    if locked < datetime.combine(signal, time(15), BJ):
        raise ValueError('锁定时间早于这天收盘，电脑时间可能不对')
    if locked > received.astimezone(BJ) + timedelta(minutes=10):
        raise ValueError('锁定时间比收到的时间还晚，电脑时间可能不对')
    return dict(day=day, universe=dict(id=uni['id'], lists=lists), picks=picks, none=not picks, market=market,
                note=note, locked_at=locked.isoformat(timespec='seconds'))


def receipts() -> list[dict]:
    path = _root() / 'receipts.jsonl'
    out = []
    for line in path.read_text(encoding='utf-8').splitlines() if path.is_file() else []:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue      # 断电留下的半行
    return out


def collect(log, inbox: Path | None = None, now: datetime | None = None) -> int:
    """把下载文件夹里「锁定今晚所选」的文件收进 data/user_picks/。收不了的留在原处，原因写进 rejects.json 给历史页。"""
    inbox = inbox or _downloads()
    if inbox is None or not inbox.is_dir():
        return 0
    now = now or datetime.now(BJ)
    root = _root()
    (root / 'files').mkdir(parents=True, exist_ok=True)
    known = {r.get('sha256') for r in receipts()}
    rejects, n = {}, 0
    # 浏览器重名加「 (1)」的排在原名后面，同一份内容只留原名那份
    for path in sorted((p for p in inbox.iterdir() if p.is_file() and FILE.fullmatch(p.name)),
                       key=lambda p: ('(' in p.name, p.name)):
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest in known:          # 一模一样的已经收过（比如上次删下载时断了），这份是重复的
            path.unlink()
            continue
        try:
            rec = _parse(raw, now)
            if _day_universe(rec['day']) is None:
                raise ValueError(f'本机没有 {rec["day"]} 的复盘名单')
        except ValueError as exc:
            rejects[path.name] = str(exc)
            continue
        dest = root / 'files' / path.name
        if dest.exists():
            dest = dest.with_name(f'{dest.stem}-{digest[:8]}.json')
        shutil.copyfile(path, dest)
        line = dict(file=dest.name, sha256=digest, received_at=now.isoformat(timespec='seconds'), **rec)
        with (root / 'receipts.jsonl').open('a', encoding='utf-8') as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + '\n')
        known.add(digest)
        path.unlink()
        n += 1
    tmp = root / 'rejects.json.tmp'
    tmp.write_text(json.dumps(rejects, ensure_ascii=False, indent=1), encoding='utf-8')
    os.replace(tmp, root / 'rejects.json')
    if n:
        log(f'收到「锁定今晚所选」{n} 个文件')
    if rejects:
        log('下载文件夹里没收的：' + '；'.join(f'{k}（{v}）' for k, v in rejects.items()))
    return n


def _rejects() -> dict:
    path = _root() / 'rejects.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _direction(a, b, eps) -> str:
    d = round(float(b) - float(a), 6)
    return 'up' if d > eps else 'down' if d < -eps else 'flat'


def _show(key: str, v) -> str:
    unit = MARKET[key][3]
    return f'{v * 100:.0f}%' if unit == '%' else f'{v:.0f} {unit}'


def _calls(day: str, market: dict, sums: dict, days: list[str]) -> list[dict]:
    """晚上选的升平降，对下一个交易日的读数。相邻两天都要有数；后一天记了 previous_day 的，要正好是前一天
    （12-07 以前的摘要没记这一项，按本地相邻的两天算）。"""
    i = days.index(day) if day in days else None
    nxt = days[i + 1] if i is not None and i + 1 < len(days) else None
    if nxt and sums[nxt].get('previous_day') not in (day, None):
        nxt = None
    window = days[max(0, i - BASE_DAYS):i + 1] if i is not None else []
    out = []
    for key, call in market.items():
        title, field, eps, _ = MARKET[key]
        item = dict(key=key, title=title, call=CALLS[call], hit=None, base=None, text='')
        a = sums.get(day, {}).get(field)
        b = sums[nxt].get(field) if nxt else None
        if nxt is None:
            item['text'] = '待结算'
        elif a is None or b is None:
            item['text'] = '有一天没取到，不可判'
        else:
            actual = _direction(a, b, eps)
            item.update(hit=actual == call, text=f'实际{CALLS[actual]}（{_show(key, a)} → {_show(key, b)}）')
        pairs = [_direction(sums[p][field], sums[q][field], eps) for p, q in zip(window, window[1:])
                 if sums[q].get('previous_day') in (p, None) and sums[p].get(field) is not None
                 and sums[q].get(field) is not None]
        if len(pairs) >= BASE_MIN:
            item['base'] = pairs.count(call) / len(pairs)
        out.append(item)
    return out


def _result(row, settled: bool) -> tuple[float | None, str]:
    """「次日开盘买、第 2 天收盘卖」扣成本后的收益（track.csv 的 d2）；开盘涨停买不进算 0，留现金不递补。"""
    if row is None:
        return None, '缺数'
    if row.buy == 1:
        return (float(row.d2), '') if pd.notna(row.d2) else (None, '缺数' if settled else '待结算')
    if row.buy == 0:
        return (0.0, '买不进') if '涨停' in str(row.exit) else (None, '次日没行情')
    return None, '缺数' if settled else '待结算'


def _night(lock: dict, on_time: bool, relocks: int, track: pd.DataFrame, current: str | None, settled: bool) -> dict:
    day, picks = lock['day'], lock['picks']
    rows = {r.code: r for r in track[track['date'] == day].drop_duplicates('code').itertuples()} if len(track) else {}
    group = {}
    for k in ORDER:
        for c in lock['universe']['lists'].get(k, []):
            group.setdefault(c, k)
    res = {c: _result(rows.get(c), settled) for c in group}
    names = {c: getattr(rows.get(c), 'name', None) for c in picks}
    night = dict(day=day, locked_at=lock['locked_at'], on_time=on_time, relocks=relocks, none=lock['none'], diff=None,
                 picks=[dict(code=c, name=names[c] if isinstance(names[c], str) and names[c] else c, ret=res[c][0],
                             text=res[c][1], group=group[c]) for c in picks], groups=[])
    chosen = [k for k in ORDER if any(group[c] == k for c in picks)]
    for k in chosen:
        others = [res[c][0] for c in group if group[c] == k and c not in picks]
        known = [v for v in others if v is not None]
        night['groups'].append(dict(key=k, title=TITLES[k], n=len(others), known=len(known),
                                    mean=sum(known) / len(known) if known else None))
    if lock['none']:
        night['status'] = 'none'
    elif not on_time:
        night['status'] = 'late'
    elif current != lock['universe']['id']:
        night['status'] = 'mismatch'
    elif any(p['ret'] is None for p in night['picks']):
        night['status'] = 'pending' if any(p['text'] == '待结算' for p in night['picks']) else 'missing'
    elif any(g['mean'] is None for g in night['groups']):
        night['status'] = 'nopair'
    else:
        night['status'] = 'paired'
        mine = {k: [p['ret'] for p in night['picks'] if p['group'] == k] for k in chosen}
        night['diff'] = sum(len(mine[g['key']]) / len(picks) * (sum(mine[g['key']]) / len(mine[g['key']]) - g['mean'])
                            for g in night['groups'])
    return night


def _cutoff(day: str, calendar: list[str]) -> datetime:
    """下一个交易日 9:15（集合竞价开始）；本机还不知道下一个交易日时按下一个工作日算，只会更严。"""
    later = [d for d in calendar if d > day]
    nxt = date.fromisoformat(later[0]) if later else date.fromisoformat(day) + timedelta(days=1)
    while not later and nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return datetime.combine(nxt, time(9, 15), BJ)


def review(track: pd.DataFrame | None = None) -> dict | None:
    """历史页「我的挑选」用：每晚一行，加上满门槛才给的平均差、「明天市场」对了几项。没有任何记录时 None。"""
    recs, rejects = receipts(), _rejects()
    if not recs and not rejects:
        return None
    if track is None:
        track = (pd.read_csv(paths.TRACK, dtype={'date': str, 'code': str}, encoding='utf-8-sig')
                 if recs and paths.TRACK.is_file() else pd.DataFrame(columns=['date', 'code']))
    calendar = sorted(p.name for p in paths.DAILY.glob('????-??-??') if p.is_dir())
    sums = {}
    for path in sorted(paths.DAILY.glob('????-??-??/summary.json')):
        sums[path.parent.name] = json.loads(path.read_text(encoding='utf-8'))
    days = list(sums)
    by_day = {}
    for r in recs:
        by_day.setdefault(r['day'], []).append(r)
    nights, calls = [], []
    for day in sorted(by_day, reverse=True):
        locks = sorted(by_day[day], key=lambda r: r['locked_at'])
        cut = _cutoff(day, calendar)
        timely = [r for r in locks if datetime.fromisoformat(r['locked_at']) < cut]
        lock = (timely or locks)[-1]
        universe_now = _day_universe(day)
        current = universe_id(universe_now) if universe_now is not None else None
        settled = sum(d > day for d in days) >= 2
        night = _night(lock, bool(timely), len(locks) - 1, track, current, settled)
        if timely and lock['market']:
            night['market'] = _calls(day, lock['market'], sums, days)
            calls.extend(night['market'])
        nights.append(night)
    paired = [n for n in nights if n['status'] == 'paired']
    picks = sum(len(n['picks']) for n in paired)
    judged = [c for c in calls if c['hit'] is not None]
    based = [c['base'] for c in judged if c['base'] is not None]
    enough = len(paired) >= MIN_NIGHTS and picks >= MIN_PICKS
    return dict(nights=nights, rejects=rejects, counted=sum(n['on_time'] for n in nights),
                none=sum(n['status'] == 'none' for n in nights), late=sum(not n['on_time'] for n in nights),
                paired=len(paired), picks=picks,
                diff=sum(n['diff'] for n in paired) / len(paired) if enough else None,
                above=sum(n['diff'] > 0 for n in paired), below=sum(n['diff'] < 0 for n in paired),
                calls=len(calls), judged=len(judged), hits=sum(c['hit'] for c in judged),
                base=sum(based) / len(based) if based else None)
