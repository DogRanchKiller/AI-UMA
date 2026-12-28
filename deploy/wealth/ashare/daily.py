"""四个日常命令：close（盘后复盘）、midday（午间资金）、auction（早盘竞价）、backfill（补历史）。

全部可重跑：同一天再跑一次会覆盖当天的结果，不会重复记账。
是不是交易日由行情自己的日期判断（快照里的交易日、涨停池返回的日期），不靠节假日表。
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import tempfile
from time import monotonic
from contextvars import ContextVar
from datetime import date, datetime, time, timedelta

import pandas as pd

from . import (advice, bars, board, brief, duel, frozen, live, online, paths, patterns, recap, recommend, regime, relay, report, rules,
               industry_flow, market_read, run_status, sources, themes, track, trend, user_picks, web, web_history, web_recommend)
from .run_status import status
from .net import MarketRedirect, repair_deadline
from .sources import SOURCE_PENDING, saved_source as _saved_source, source_kind as _source_kind

INFO = paths.DATA / 'info.csv'      # 代码 → 名称、行业，取自最近的快照
RULES = paths.DATA / rules.RULES_CSV
CHECKUP_TOTAL = paths.DATA / 'checkup_total.csv'
MIN_SNAPSHOT = 1000                 # 东财快照少于这么多只，当作没取全，改用腾讯
pending_refresh = ContextVar('pending_refresh', default=None)  # CLI 完成本地工作并记状态后才打包
reports_only = ContextVar('reports_only', default=False)


class Skip(Exception):
    """不是该运行的时候（非交易日、时间不对）。退出码 0。"""


def log(msg: str) -> None:
    line = f'[{datetime.now():%m-%d %H:%M:%S}] {msg}'
    print(line, flush=True)
    if reports_only.get():
        return
    paths.LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(paths.LOG, 'a', encoding='utf-8') as fh:
        fh.write(line + '\n')


def _write_csv(df: pd.DataFrame, path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    df.to_csv(tmp, index=False, encoding='utf-8-sig')
    os.replace(tmp, path)


def _write_text(text: str, path) -> None:
    if reports_only.get() and not path.is_relative_to(paths.REPORTS):
        if path.is_relative_to(paths.DATA/'dialogue'):
            return
        raise ValueError(f'本机重建禁止写入复盘目录外的文件：{path.name}')
    path.parent.mkdir(parents=True, exist_ok=True)
    # 不同命令收尾时都会刷新历史页，各用自己的临时文件。
    tmp = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(text)
        os.replace(tmp.name, path)
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


def _read_csv(path):
    return pd.read_csv(path, dtype={'code': str}, encoding='utf-8-sig') if os.path.exists(path) else None


def load_info() -> pd.DataFrame:
    if not os.path.exists(INFO):
        return pd.DataFrame(columns=['code', 'name', 'industry'])
    return _read_csv(INFO).drop_duplicates('code', keep='last').reset_index(drop=True)


def _update_info(snap: pd.DataFrame, overwrite: bool = True, day=None) -> pd.DataFrame:
    """并入名称和行业。涨停池的行业名被截成 4 个字（「计算机设备」只给「计算机设」），
    所以涨停池用 overwrite=False：只给还没有行业的票补上，不覆盖快照给的全称。"""
    old = load_info()
    new = snap[['code', 'name', 'industry']].drop_duplicates('code', keep='last').copy()
    new['industry'] = new['industry'].fillna('')
    new['name_date'] = str(day or (_data_day(snap) if 'trade_date' in snap else ''))
    if len(old):
        known = new['code'].map(old.set_index('code')['industry']).fillna('')
        use_old = (known != '') if not overwrite else (new['industry'] == '')
        new['industry'] = new['industry'].where(~use_old, known)
        meta = old.set_index('code')
        old_dates = new.code.map(meta.get('name_date', pd.Series(dtype=str))).fillna('')
        keep = old_dates.gt(new.name_date)
        if not overwrite:
            keep |= new.code.isin(meta.index) & (old_dates.eq('') | old_dates.eq(new.name_date))
        new.loc[keep,'name'] = new.code.map(meta.name)[keep]
        new.loc[keep,'name_date'] = old_dates[keep]
        new = pd.concat([old[~old['code'].isin(new['code'])], new], ignore_index=True)
    _write_csv(new.sort_values('code'), INFO)
    return new


def _with_sina_flow(snap, flow):
    prices = snap[['code', 'close', 'amount']].merge(flow, on='code')
    # 收盘后新浪不含尾盘集合竞价：现价是竞价前的，成交额约少 0.5%（12-07 实测中位 99.5%，最低 86%）。
    # 所以价格放宽到 2%，再看成交额；拿 12-04 的收盘去比 12-07 的新浪，成交额落在区间里的只有 9%。
    ratio = prices['flow_amount'] / prices['amount']
    matched = (prices['flow_close'] / prices['close'] - 1).abs().lt(.02) & ratio.between(.9, 1.02)
    same = matched.sum()
    if len(prices) < .95 * len(snap) or same < .90 * len(prices):
        raise ValueError(f'无法确认同一时段：代码重叠 {len(prices)}/{len(snap)}，价格和成交额相符 {same}/{len(prices)}')
    net = snap.code.map(sources.flow_values(prices.loc[matched].set_index('code'), sources.SINA_SOURCE))
    if not net.notna().any():
        raise ValueError('重叠股票都没有资金净额')
    return snap.assign(net_main=net)


MIDDAY_WINDOW = ('113000', '130000')
CLOSE_WINDOW = ('150000', '240000')


def _choose_flow(names, em, sina, typical, *, closing, prior=None):
    """两套净额各自按代码补齐后，只用可交易主板股比较，整批采用一个口径。"""
    live = set(names.index[names.map(board.tradable_name)])
    previous = live.intersection(prior) if prior is not None else set()
    expected = len(live) + max(0, typical - len(names))
    east, backup = len(live.intersection(em)), len(live.intersection(sina))
    src = '东财'
    if closing and east and east >= .95 * expected:
        reason = '达到主板合计 95% 门槛'
    elif east == backup:
        reason = '有效覆盖相同，优先东财'
    elif east > backup:
        reason = '东财有效覆盖更多'
    elif closing and previous and len(previous) >= .95 * (len(previous) + max(0, typical - len(prior))):
        reason = '已存东财主板合计达标，新浪仅多出新增股票'
    else:
        src = sources.SINA_SOURCE
        reason = ('东财未达主板合计 95% 门槛，' if closing else '') + '新浪有效覆盖更多，降级为个股净额'
    log(f'资金择优：东财有效 {east}/{expected} 只，新浪有效 {backup}/{expected} 只，'
        f'采用{sources.FLOW_NAMES[src]}（{reason}）')
    return src


def take_snapshot(today: date | None = None, with_flow: bool = True, qq_window=None, saved=None,
                  as_of: datetime | None = None) -> tuple[pd.DataFrame, str]:
    """东财快照，备用腾讯行情；需要资金时核对新浪价格再补个股净额。
    有资金的快照默认按收盘核价。saved 仅用于核对当天同一时段已有的行情覆盖。"""
    today = today or date.today()
    cutoff = today.isoformat()
    window = qq_window or (CLOSE_WINDOW if with_flow else None)

    def latest_rows(frame: pd.DataFrame) -> pd.DataFrame:
        if frame.empty:
            return frame
        dates = frame.trade_date.astype(str)
        valid = dates <= cutoff
        return frame[valid & dates.eq(dates[valid].max())].drop_duplicates('code', keep=False)

    info = load_info()
    typical = len(info)
    if not typical:
        counts = bars.load().groupby('date').size().tail(5)
        typical = int(counts.median()) if len(counts) else MIN_SNAPSHOT
    choices = []
    check_qq = True
    try:
        snap = latest_rows(sources.snapshot())
        if not snap.empty:
            if 'net_main' in snap:
                snap = snap.assign(net_main=sources.flow_values(snap, '东财'))
            choices.append((snap, '东财'))
        if not snap.attrs.get('partial') and len(snap) >= .95 * typical and _data_day(snap) == today:
            if not with_flow or (saved is None and 'net_main' in snap and snap.net_main.notna().all()):
                return snap, '东财'
            check_qq = False
        else:
            log(f'东财快照日期或覆盖不足（{len(snap)} 只，平时约 {typical} 只），核对腾讯')
    except Exception as exc:
        detail = str(exc) if isinstance(exc, MarketRedirect) else type(exc).__name__
        log(f'东财快照失败（{detail}），改用腾讯')
    if check_qq:
        codes = info['code'].tolist() or sorted(bars.load()['code'].unique())
        token = sources.snapshot_request.set((window, as_of))
        try:
            qq = latest_rows(sources.snapshot_qq(codes))
            if len(qq):
                choices.append((qq, sources.QQ_SOURCE))
        except Exception as exc:
            if not choices:
                raise
            log(f'腾讯行情未采用（{type(exc).__name__}）')
        finally:
            sources.snapshot_request.reset(token)
    if not choices:
        raise ValueError('没有带行情日期的快照')
    snap, src = max(choices, key=lambda pair: (_data_day(pair[0]), len(pair[0])))
    if len(choices) == 2 and _data_day(choices[0][0]) == _data_day(choices[1][0]):
        em, qq = choices[0][0], choices[1][0]
        if ('net_main' in em and em.net_main.notna().any()) or not em.code.isin(qq.code).all() or len(em) >= len(qq):
            snap, src = em, '东财'
            extra = qq[~qq['code'].isin(em['code'])]
            if len(extra):
                # 同日只补价格等行情，保留原有东财资金；腾讯补进来的票没有行业和净额。
                extra = extra.assign(net_main=float('nan'), industry='')
                snap = pd.concat([em, extra.reindex(columns=em.columns)], ignore_index=True)
                snap = snap.sort_values('code').reset_index(drop=True)
                snap.attrs['qq_extra'] = len(extra)
                snap.attrs['qq_codes'] = tuple(extra.code)
                log(f'东财快照 {len(em)} 只，腾讯另补 {len(extra)} 只行情（没有资金和行业）')
    covered = len(snap)
    if saved is not None and _data_day(snap) == today:
        # 资料表为空时，重跑也沿用近五日估计值，不能用最低快照数替代。
        snap.attrs['flow_typical'] = typical
        covered += (~saved.code.isin(snap.code)).sum()
    if covered < typical / 2:
        if window != AUCTION_WINDOW:
            raise ValueError(f'{src}快照只有 {len(snap)} 只，平时约 {typical} 只')
        # 竞价只对照昨晚名单，每张名单写明今早列出几只；全市场少了不挡竞价表（盘后照旧要够数）
        log(f'竞价快照只有 {len(snap)} 只（{src}，平时约 {typical} 只），按昨晚名单的覆盖出表')
    if with_flow and _data_day(snap) == today and (src == sources.QQ_SOURCE or 'net_main' not in snap
                                                  or snap.net_main.isna().any()):
        if not {'close', 'amount'} <= set(snap):
            return snap, src
        if 'net_main' not in snap:
            snap = snap.assign(net_main=float('nan'))
        try:
            checked = _with_sina_flow(snap, sources.sina_flow())
        except Exception as exc:
            log(f'新浪资金未采用，有效 0 只（{type(exc).__name__}：{exc}）')
        else:
            sina = checked.set_index('code').net_main.dropna().to_dict()
            if saved is not None:
                if src == sources.QQ_SOURCE:
                    return checked, sources.SINA_SOURCE
                # 同源断批可能互补，等合并同一时段的存档后再比较。
                snap.attrs['other_flow'] = (sources.SINA_SOURCE, sina)
            else:
                quotes = snap.set_index('code')
                em = quotes.net_main.dropna().index if src == '东财' else ()
                if _choose_flow(quotes.name, em, sina, typical, closing=window == CLOSE_WINDOW) == sources.SINA_SOURCE:
                    if src == '东财':
                        checked.attrs.setdefault('qq_codes', ())
                    return checked, sources.SINA_SOURCE
    return snap, src


def _data_day(snap: pd.DataFrame) -> date:
    return date.fromisoformat(str(snap['trade_date'].dropna().astype(str).max()))


POOL_NAMES = {'zt': '涨停池', 'zb': '炸板池', 'dt': '跌停池', 'yzt': '昨日涨停池'}
ZT_REBUILT = '东财涨停池这天的名单不完整，按下一个交易日的「昨日涨停」名单重建，没有首封时间、炸板次数和封单'
THS_POOL_NOTE = '{}东财没取到，用的是同花顺的'


def _pool(kind: str, day: date) -> tuple[date | None, pd.DataFrame | None, bool]:
    try:
        got, df = sources.pool(kind, day)
        return got, df, got == day and df is not None
    except sources.PoolError as exc:
        log(str(exc))
        return None, None, exc.queryable
    except Exception as exc:
        log(f'{kind} 池取数失败（{type(exc).__name__}）')
    return None, None, False


def _zt_from_next_day(day: date, f: pd.DataFrame) -> pd.DataFrame | None:
    """用下一个交易日的昨日涨停池重建 day 的涨停池；还没有下一个交易日或取不到时返回 None。

    名单和连板数与东财涨停池一致（2026-11-16 到 12-03 的干净回包逐只对过），收盘价、涨幅、成交额取日线。
    昨日涨停池会把 day 当天停牌的票按它最后一个交易日列进来：日线里 day 之前有、当天没有的去掉。
    """
    later = [d for d in sources.trade_days(day + timedelta(days=1), day + timedelta(days=20)) if d > day]
    if not later:
        return None
    y = _cached_pool(paths.day_dir(later[0]),'yzt')
    if y is None:
        got, y, _ = _pool('yzt', later[0])
        if got != later[0]:
            return None
    d = str(day)
    bar = f[f['date'] == d].set_index('code')
    y = y[y['code'].isin(bar.index) | ~y['code'].isin(set(f.loc[f['date'] < d, 'code']))]
    log(f'{day} 涨停池改用 {later[0]} 的昨日涨停池重建：{len(y)} 只')
    return pd.DataFrame({'code': y['code'], 'name': y['name'], 'close': y['code'].map(bar['close']),
                         'pct': y['code'].map(bar['pct']) * 100, 'amount': y['code'].map(bar['amount']),
                         'industry': y['industry'], 'boards': y['y_boards']}).reset_index(drop=True)


def _ths_pool(kind, day, f):
    df = sources.ths_pool(kind, day)
    if df.empty:
        return df
    quotes = _snapshot_rows(paths.day_dir(day), require_date=False)
    if quotes is None and f is not None:
        quotes = f.loc[f.date == str(day)]
    if quotes is not None:
        quotes = quotes.set_index('code')
        if 'amount' in quotes:
            df['amount'] = df.code.map(quotes.amount)
        if kind == 'zb' and {'high', 'low', 'preclose'} <= set(quotes):
            amplitude = (quotes.high - quotes.low) / quotes.preclose.where(quotes.preclose > 0) * 100
            df['amplitude'] = df.code.map(amplitude)
    df['industry'] = df.code.map(load_info().set_index('code').industry)
    return df


def _pools(day: date, f: pd.DataFrame, *, missing_only=False) -> dict:
    """东财取不到才用同花顺；两者都不可用时保留存档，缺涨停池再尝试次日重建。"""
    out = {}
    zt_ok = False
    checked_zt = False
    for kind in ('zt', 'zb', 'dt', 'yzt'):  # zt 必须在最前
        cached = paths.day_dir(day) / f'{kind}.csv'
        saved = _cached_pool(cached.parent,kind)
        if monotonic() >= repair_deadline.get() or (missing_only and saved is not None):
            out[kind] = saved
            continue
        got, df, queryable = _pool(kind, day)
        if kind == 'zt':
            checked_zt = True
            zt_ok = queryable
        elif got is None and df is not None and df.attrs.get('empty_pool'):
            if not checked_zt:
                # 太久以前也返回 tc=0。磁盘上有旧涨停池不能证明接口现在仍能查这天。
                _, _, zt_ok = _pool('zt',day)
                checked_zt = True
            if zt_ok:
                got = day
        ths = False
        if (got != day and kind in sources.THS_POOLS and monotonic() < repair_deadline.get()
                and (saved is None or (kind == 'zt' and (cached.parent / 'zt_rebuilt').exists()))):
            try:
                df = _ths_pool(kind, day, f)
                if kind in ('zb', 'dt') and df.empty and (out['zt'] is None or out['zt'].empty):
                    raise sources.PoolError('没有非空的当天涨停池，不能核实空池')
                got, ths = day, True
            except Exception as exc:
                log(f'同花顺{POOL_NAMES[kind]} {day} 没取到（{type(exc).__name__}：{exc}）')
        if kind == 'zt' and got != day and saved is None and f is not None and monotonic() < repair_deadline.get():
            df = _zt_from_next_day(day, f)
            if df is not None:
                got, out['note'] = day, ZT_REBUILT
        if got == day:
            _write_csv(df, cached)
            if df.empty:
                _write_text('已核实',cached.with_suffix('.empty'))
            else:
                cached.with_suffix('.empty').unlink(missing_ok=True)
            if ths:
                _write_text('同花顺', cached.with_suffix('.ths'))
            else:
                cached.with_suffix('.ths').unlink(missing_ok=True)
            if kind == 'zt' and out.get('note'):
                _write_text('重建',cached.parent/'zt_rebuilt')
            elif kind == 'zt':
                (cached.parent/'zt_rebuilt').unlink(missing_ok=True)
            out[kind] = df
            if len(df):
                _update_info(df, overwrite=False, day=day)
        else:
            out[kind] = saved
    if out['zt'] is not None and ((paths.day_dir(day)/'zt_rebuilt').exists() or 'first_seal' not in out['zt']):
        out['note'] = ZT_REBUILT
    return out


def _trade_evidence(days):
    traded = {}
    for day in days:
        directory = paths.day_dir(day)
        for name in ('market','zt','dt','zb'):
            frame = sources.saved_table(directory / f'{name}.csv', require_date=name == 'market', log=log)
            if frame is not None:
                for code in frame.code:
                    traded.setdefault(code, set()).add(str(day))
    return traded


def ensure_bars(through: date, log=log, *, deadline=None, repair_short=False, full_window=False) -> pd.DataFrame:
    """本地日线补到 through（含）为止缺的交易日。"""
    b = bars.load()
    if b.empty:
        start = (through - timedelta(days=220)).isoformat()
        log(f'本地日线为空，从 {paths.SEED} 起步（{start} 起）')
        b = bars.seed(start)
    deadline = deadline if deadline is not None else monotonic()+900
    start = date.fromisoformat(b.date.min()) if full_window else date.fromisoformat(b.date.max()) - timedelta(days=40)
    days = sources.trade_days(start, through)
    days = sorted(set(days) | {date.fromisoformat(p.parent.name) for p in paths.DAILY.glob('????-??-??/summary.json')
                              if str(through-timedelta(days=40)) <= p.parent.name <= str(through)})
    evidence = _trade_evidence(days)
    progress = paths.DATA/'bar_repair.json'
    pending = json.loads(progress.read_text(encoding='utf-8')) if progress.is_file() else {}
    known = set(zip(b.code,b.date))
    restore = []
    for day in days:
        snap = _snapshot_rows(paths.day_dir(day))
        if snap is None or not (set(bars.COLS[:-1]) - {'date'}).issubset(snap):
            continue
        absent = snap[~snap.code.map(lambda code:(code,str(day)) in known)]
        if len(absent):
            usable = bars.from_snapshot(absent, day, log=log)
            if not usable.empty:
                restore.append(usable)
    if restore:
        b = bars.upsert(b,pd.concat(restore,ignore_index=True),calendar=days,traded=evidence)
        bars.save(b)
    halts = {}
    if paths.HOME != paths.ROOT and paths.enabled('formal'):
        targets = set(bars.missing_days(b, days, b.date.min()))
        targets.update(bars.isolated_gaps(b,days))
        packed = []
        for day in sorted(targets, reverse=True):
            if monotonic() >= deadline:
                break
            rows, pauses = bars.daypack(b,day,log)
            if pauses or not rows.empty:
                halts[str(day)] = pauses
            if not rows.empty:
                packed.append(rows)
        if packed:
            b = bars.upsert(b,pd.concat(packed,ignore_index=True),calendar=days,traded=evidence)
            bars.save(b)
    miss = bars.missing_days(b, days, b['date'].min())
    for day in sorted(set(miss) | {date.fromisoformat(d) for d in pending if d <= str(through)}):
        if monotonic() >= deadline:
            break
        known = set(b.loc[b.date==str(day),'code']); completed = set(pending.get(str(day),[]))
        completed.update(halts.get(str(day), ()))
        codes = sorted(set(b.code)-known-completed)
        log(f'补日线 {day}，剩 {len(codes)} 只')
        try:
            new = bars.fetch_days(codes,day,day,log,deadline=deadline,completed=completed)
        except OSError as exc:
            log(f'补日线暂停：{exc}')
            break
        b = bars.upsert(b,new,calendar=days,traded=evidence)
        if len(new):
            bars.save(b)
        if set(codes)-completed:
            pending[str(day)] = sorted(completed)
        else:
            pending.pop(str(day),None)
        if pending:
            _write_text(json.dumps(pending),progress)
        else:
            progress.unlink(missing_ok=True)
    known = set(zip(b.code,b.date))
    gaps = [(code,date.fromisoformat(d),date.fromisoformat(d)) for code,dates in evidence.items()
            for d in sorted(dates) if (code,d) not in known][:50]
    if gaps:
        log(f'补个股漏掉的日子：{len(gaps)} 处')
        parts = []
        for code,beg,end in gaps:
            if monotonic() >= deadline:
                break
            try:
                parts.append(bars.fetch_days([code],beg,end,log,deadline=deadline))
            except OSError as exc:
                log(f'补个股日线暂停：{exc}')
                break
        parts = [p for p in parts if len(p)]
        if parts:
            b = bars.upsert(b, pd.concat(parts, ignore_index=True), calendar=days,traded=evidence)
            bars.save(b)
    # 没有快照的漏行也可能藏在覆盖正常的一天。按昨收断点小批核实，避免逐只请求东财。
    if monotonic() < deadline:
        inferred = {}
        for code, start, end in bars.holes(b, days):
            if start == end and code in halts.get(str(start), set()):
                continue
            if not any(str(start) <= d <= str(end) for d in pending):
                inferred.setdefault((start, end), []).append(code)
        for (start, end), codes in inferred.items():
            if monotonic() >= deadline:
                break
            try:
                rows = bars._baostock_days(codes, start, end, log, deadline=deadline)
            except OSError as exc:
                log(f'昨收断点补取暂停：{exc}')
                break
            if not rows.empty:
                log(f'BaoStock 补昨收断点 {start} 至 {end}：{len(rows)} 行')
                b = bars.upsert(b, rows, calendar=days, traded=evidence)
                bars.save(b)
    if repair_short and monotonic()<deadline:
        extra=bars.short_history(b,load_info(),date.fromisoformat(b.date.min()),deadline,log)
        if len(extra):
            b=bars.upsert(b,extra,calendar=days,traded=evidence)
            bars.save(b)
    repaired = bars.repair_chains(b, days, evidence, deadline, log, halts=halts)
    if repaired is not b:
        b = repaired
        bars.save(b)
    b.attrs.update(calendar=days,traded=evidence)
    return b


def _features(b: pd.DataFrame) -> pd.DataFrame:
    # 成交证据只用于补日线和复权，分组计算时 pandas 会为每组深拷贝整份 attrs。
    b.attrs.pop('traded', None)
    # 只用最近 120 个交易日，够算形态和名单的事后结果，也快
    keep = bars.dates(b)[-120:]
    return patterns.signals(patterns.features(b[b['date'].isin(keep)]))


def _summaries(upto: str, n: int = 5) -> list[dict]:
    rows = []
    if n <= 0:
        return rows
    files = sorted(p for p in paths.DAILY.glob('????-??-??/summary.json') if p.parent.name <= upto)
    for f in files[-n:]:
        summary = json.loads(f.read_text(encoding='utf-8'))
        summary['amount'] = report.market_amount(summary)
        rows.append(summary)
    return rows


def _industry_frame(frame, meta):
    if frame is None or frame.empty:
        return pd.DataFrame(columns=['code', 'industry', 'boards', 'net_main', 'list'])
    frame = frame.copy()
    known = frame['code'].map(meta['industry']).replace('', pd.NA)
    frame['industry'] = known.fillna(frame.get('industry', ''))
    known_name = frame['code'].map(meta['name'])
    name = frame.get('name', known_name).replace('', pd.NA).fillna(known_name).fillna(frame['code'])
    return frame[frame['code'].map(board.is_main) & name.map(board.tradable_name)
                 & frame['industry'].notna() & frame['industry'].ne('')]


def _cached_pool(directory, kind):
    df = sources.saved_table(directory / f'{kind}.csv', log=log)
    if df is None or (df.empty and not (directory/f'{kind}.empty').exists()):
        return None  # 旧空文件没有成功凭据，留到晚间补取
    return df


def industry_days(day, n=5) -> dict:
    return _industry_review(day, n)[0]


def _industry_review(day, n=5):
    day = str(day)
    if n < 1:
        return {'days': [], 'rows': []}, {'verified': [], 'cooled': []}
    prior = sorted(p.name for p in paths.DAILY.glob('????-??-??') if p.name < day and
                   any((p / name).is_file() for name in ('summary.json', 'zt.csv', 'picks.csv')))
    days = (prior + [day])[-min(n, 5):]
    meta = load_info().set_index('code')
    directory = paths.day_dir(day)
    picks = _industry_frame(_read_csv(directory / 'picks.csv'), meta)
    counts, verified = [], []
    for d in days:
        pool = _cached_pool(paths.day_dir(d), 'zt')
        verified.append(pool is not None)
        if pool is None:   # 缺池那天的首板和连板已由 recap 按日线整理
            historical = picks if d == day else _industry_frame(_read_csv(paths.day_dir(d) / 'picks.csv'), meta)
            sealed = historical[historical['list'].isin(['first', 'ladder'])]
        else:
            sealed = _industry_frame(pool, meta)
        sealed = sealed.drop_duplicates('code')
        counts.append(sealed['industry'].value_counts())
    moves = pd.concat(counts, axis=1).fillna(0).astype(int)
    total = moves.sum(axis=1)
    ranking = pd.DataFrame({'today': moves.iloc[:, -1], 'total': total}).sort_index()
    ranking = ranking[(ranking['today'] > 0) | (total >= 3)].sort_values(['today', 'total'], ascending=False)
    first = sealed[sealed['boards'] == 1]['industry'].value_counts()
    ladder = sealed[sealed['boards'] >= 2]['industry'].value_counts()
    top = sealed.groupby('industry')['boards'].max()
    unknown = set(sealed.loc[sealed['boards'].isna(), 'industry'])
    broken_pool = _cached_pool(directory, 'zb')
    broken = _industry_frame(broken_pool, meta).drop_duplicates('code')['industry'].value_counts()
    summary = directory/'summary.json'
    net = {}
    if not summary.exists() or json.loads(summary.read_text(encoding='utf-8')).get('net_main',0) is not None:
        market = _industry_frame(_snapshot_rows(directory, require_date=False), meta)
        if 'net_main' in market and _source_kind(_saved_source(directory, market)) == '东财':
            market['net_main'] = sources.flow_values(market, '东财')
            net = market.groupby('industry')['net_main'].agg(lambda g: g.sum(min_count=len(g)))
    selected = picks.drop_duplicates('code')['industry'].value_counts()
    rows = [{'industry': ind, 'zt': moves.loc[ind].tolist(), 'first': None if ind in unknown else int(first.get(ind, 0)),
             'ladder': None if ind in unknown else int(ladder.get(ind, 0)),
             'zb': int(broken.get(ind, 0)) if broken_pool is not None else None,
             'top': None if ind in unknown else int(top.get(ind, 0)),
             'net': recap._yi(net.get(ind)), 'picks': int(selected.get(ind, 0))} for ind in ranking.index[:12]]
    cooled = []
    if len(days) >= 2 and all(verified[-2:]):
        faded = moves[(moves.iloc[:, -2] >= 2) & (moves.iloc[:, -1] < 2)]
        cooled = [f'{name} {a} → {b}' for name, a, b in faded.iloc[:, -2:].itertuples(name=None)]
    return {'days': days, 'rows': rows}, {'verified': verified, 'cooled': cooled}


def theme_days(day, n=5, *, b=None) -> dict:
    day = str(day)
    if n < 1:
        return {'days': [], 'ok': [], 'rows': []}
    prior = [d for d in bars.dates(b if b is not None else bars.load()) if d < day]
    directory = paths.day_dir(day)
    source = directory / 'zt.csv'
    try:
        frame = _read_csv(source if source.is_file() else directory / 'picks.csv')
    except pd.errors.EmptyDataError:
        frame = None
    boards = (frame.dropna(subset=['boards']).drop_duplicates('code').set_index('code')['boards']
              if frame is not None and 'boards' in frame else {})
    return themes.heat((prior + [day])[-n:], boards)


def history_rows() -> list[dict]:
    rows = []
    for path in sorted(paths.DAILY.glob('????-??-??/summary.json')):
        d = path.parent
        s = json.loads(path.read_text(encoding='utf-8'))
        row = {k: s.get(k) for k in ('mood', 'zt', 'zb', 'dt', 'zb_rate', 'y_zt', 'y_zt_avg', 'y_promote',
                                     'top_boards', 'net_main', 'amount')}
        row['amount'] = report.market_amount(s)
        row.update({k: s[k] for k in ('flow_count', 'flow_total', 'flow_source', 'partial_snapshot') if k in s})
        picks = _read_csv(d / 'picks.csv')
        counts = picks['list'].value_counts() if picks is not None else {}
        src = d / 'source.txt'
        source = s.get('source') or ''
        kind = 'bars' if '日线推算' in source else 'rebuilt' if '重建' in source else ''
        pool_sources = s.get('pool_source')
        ths = ('同花顺' in pool_sources.values() if pool_sources is not None
               else any((d / f'{k}.ths').is_file() for k in sources.THS_POOLS))
        missing = s.get('pool_missing') or []
        if missing:
            source = '；'.join(filter(None, [source, '没取到：' + '、'.join(POOL_NAMES.get(k, k) for k in missing)]))
            kind = kind or 'incomplete'
        elif ths and not kind:
            kind = 'ths'
        rows.append({**row, 'day': d.name, 'source': source, 'source_kind': kind,
                     'snap': src.read_text(encoding='utf-8').strip() if src.is_file() else '',
                     'page': (paths.REPORTS / f'{d.name}.html').is_file(),
                     'published': (not (d / 'published.txt').is_file()
                                   or (d / 'published.txt').read_text(encoding='utf-8') != '待发布'),
                     'lists': {k: int(counts.get(k, 0)) if picks is not None else None for k in report.LIST_TITLES}})
    return rows


def _trigger_columns(key, part, summary, spec):
    triggers = [frozen.trigger(spec, key, summary.get('mood'), row.close,
                               'top' if key == 'ladder' and row.boards == summary.get('top_boards') else 0) or {}
                for row in part.itertuples()]
    part['trigger_price'] = [item.get('price') for item in triggers]
    part['trigger_cut'] = [item.get('cut') for item in triggers]


_INDICES_UNSET = object()


def process_day(day: date, f: pd.DataFrame, snap=None, mid=None, pools=None, *, calendar=(), indices=_INDICES_UNSET) -> dict:
    """整理一天并落盘；返回 recap。"""
    pools = pools if pools is not None else _pools(day, f)
    previous = _previous(day,calendar) or f.loc[f.date < str(day),'date'].max()
    prior = _cached_pool(paths.day_dir(previous),'zt') if pd.notna(previous) else None
    typical = f.loc[f.date < str(day)].groupby('date').size().tail(5).median()
    d = paths.day_dir(day)
    r = recap.build(str(day), f, pools, snap, mid, load_info(), **_flow_sources(d, snap), previous=previous if pd.notna(previous) else None,
                    prior_zt=prior,typical=int(typical) if pd.notna(typical) else 0)
    r['summary']['pool_missing'] = [k for k in POOL_NAMES if pools.get(k) is None]
    pool_source = {}
    for k in POOL_NAMES:
        if pools.get(k) is None:
            pool_source[k] = None
        elif k == 'zt' and pools.get('note') == ZT_REBUILT:
            pool_source[k] = '重建'
        else:
            pool_source[k] = '同花顺' if (d / f'{k}.ths').is_file() else '东财'
    r['summary']['pool_source'] = pool_source
    ths = '、'.join(POOL_NAMES[k] for k in POOL_NAMES if pool_source[k] == '同花顺')
    if ths:
        r['summary']['source'] = '；'.join(filter(None, [r['summary'].get('source'), THS_POOL_NOTE.format(ths)]))
    r['summary']['previous_day'] = str(previous) if pd.notna(previous) else None
    local_days = set(f.date)
    gaps = [str(d) for d in calendar if f.date.min() < str(d) < str(day) and str(d) not in local_days]
    if gaps:
        r['summary']['missing_bar_days'] = gaps
        note = '日线缺 ' + '、'.join(gaps) + '，跨缺口的复权因子暂停续算'
        r['summary']['source'] = '；'.join(filter(None,[r['summary'].get('source'),note]))
    themes.annotate(day, r['lists'])
    spec = frozen.load()
    r['summary']['passed_hints'] = frozen.passed_hints(spec, r['summary'].get('mood'))
    for key, part in r['lists'].items():
        _trigger_columns(key, part, r['summary'], spec)
    try:
        missing = '、'.join(POOL_NAMES[k] for k in r['summary']['pool_missing'])
        pool_note = '没取到：' + missing if missing else '四个池子均已取到'
        note = '；'.join(filter(None, [r['summary'].get('source'), pool_note]))
        frozen.update(day, f, r['lists'], r['summary'].get('mood'), snap, spec, note=note)
    except Exception as exc:
        error = f'{type(exc).__name__}：{exc}'
        log(f'冻结账出错（{error}），不影响复盘')
        r['summary']['frozen_error'] = error[:200]
    rows = [df.assign(list=k) for k, df in r['lists'].items() if len(df)]
    _write_text('待发布', d/'published.txt')
    _write_csv(pd.concat(rows, ignore_index=True).reindex(columns=['list', *recap.LIST_COLS, 'reason', 'top_concept'])
               if rows else pd.DataFrame(columns=['list', *recap.LIST_COLS, 'reason', 'top_concept']),
               d / 'picks.csv')
    track.record(str(day), r['lists'])
    summary_path = d / 'summary.json'
    if (indices is _INDICES_UNSET or indices is None) and summary_path.is_file():
        saved = json.loads(summary_path.read_text(encoding='utf-8')).get('indices', _INDICES_UNSET)
        if indices is _INDICES_UNSET or (isinstance(saved, list) and saved):
            indices = saved
    if indices is not _INDICES_UNSET:
        r['summary']['indices'] = indices
    _write_text(json.dumps(r['summary'], ensure_ascii=False, indent=1, default=str), summary_path)
    return r


def publish(day: date, r: dict, f: pd.DataFrame, b=None) -> str:
    marker = paths.day_dir(day)/'published.txt'
    _write_text('待发布',marker)
    calendar = sorted(set(f['date']))
    feat = f   # 「分析所选」用收盘那张特征表；下面 f 会换成跟踪名单用的
    recent = f[f['date'].isin(calendar[-relay.WINDOW - 2:]) & f['volume'].gt(0)]
    traded = recent.groupby('date')['code'].agg(set).to_dict()    # 接力段的成交证据：日线里量 > 0 的
    picks = track.load_picks()
    if (f['date'] > str(day)).any() or (picks['date'] > str(day)).any():
        b = b if b is not None else bars.load()
        picks = picks[picks['date'] <= str(day)]
        cutoff = b[b['date'] <= str(day)]
        f = track.tracking_features(picks, _features(cutoff), cutoff)
        t = track.evaluate(picks, f)
    else:
        f = track.tracking_features(picks, f, b)
        t = track.evaluate(picks, f)
        track.save_track(t)
    recent = [r['summary'] if row['day'] == str(day) else row for row in _summaries(str(day))]
    info = load_info()
    review = track.review_summary(t, f, info)
    args = (r['summary'], recent, r['lists'], review, datetime.now())
    ind5, rotation = _industry_review(day)
    kw = dict(history=_read_csv(CHECKUP_TOTAL), ind5=ind5, fate=r['fate'],
              theme5=theme_days(day, b=b if b is not None else f))
    zt = _cached_pool(paths.day_dir(day), 'zt')
    try:
        diagnosis = market_read.build(r['summary'], recent, feat, info.set_index('code').industry, ind5 | rotation, zt)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log(f'收盘诊断未生成：{exc}')
        diagnosis = ('市场诊断待核', [('资料不足', '请查看市场概况。')])
    prior = recent[-2] if len(recent) > 1 else None
    try:
        previous = _read_csv(paths.day_dir(prior['day']) / 'picks.csv') if prior else None
        kw['changes'] = report.list_changes(r['summary'], r['lists'], prior, previous, zt)
    except (OSError, KeyError, ValueError) as exc:
        log(f'名单变化不可比：{exc}')
    text = report.daily(*args, **kw)
    codes = {code for frame in r['lists'].values() for code in frame['code']}
    codes.update(r['fate']['code'])
    if b is None:
        b = bars.load()
    cards = trend.cards(b, codes, day) if codes else {}
    seals = dict(zip(zt['code'], zt['last_seal'])) if zt is not None and 'last_seal' in zt else {}
    latest = not any(p.parent.name > str(day) for p in paths.DAILY.glob('????-??-??/summary.json'))
    analysis = _advice(day, r['lists'], feat, picks, calendar, b, cards, r['summary'])
    blind = None
    if latest:
        try:
            blind = duel.prepare(r['summary'], r['lists'], seals, cards, analysis, recent)
            if blind and paths.HOME == paths.ROOT:
                _write_text((paths.ROOT / 'scripts' / 'reveal.cmd').read_text(encoding='ascii'),
                            paths.REPORTS / '揭晓选股.cmd')
        except Exception as exc:
            log(f'人机选股准备失败：{exc}')
    if analysis:
        analysis['bookDates'] = calendar
        try:
            quotes = {c: x['c'] for c, x in analysis['stocks'].items() if x.get('c') and not x.get('d')}
            dates = set(calendar) | set(r['summary'].get('missing_bar_days') or [])
            if r['summary'].get('previous_day'):
                dates.add(r['summary']['previous_day'])
            analysis['changes'] = trend.daily_changes(feat, {str(day): quotes}, dates).get(str(day), {})
        except (ValueError, KeyError, TypeError) as exc:
            log(f'主板日线变化未生成：{exc}')
    page = web.page(*args, **kw, cards=cards, seals=seals, advice=analysis, blind=blind)
    _write_text(text, paths.REPORTS / f'{day}.md')
    _write_text(page, paths.REPORTS / f'{day}.html')
    write_doc_pages(args[-1])
    extra_md, extra_html = _write_extra(day, calendar, traded, diagnosis, info, r['summary'], r['lists'], b)
    if latest:
        _write_next(day, r, cards, review, t, args[-1], sorted(set(f['date'])))
        _latest(relay.insert_md(text, extra_md), relay.insert_html(page, extra_html))
    _write_text('等盘中页' if latest else '已发布', marker)
    if latest:
        _request_refresh()
    return text


def _write_next(day, r, cards, review, tracking, generated, market_days=None):
    """仅最新复盘写本机候选；开盘前的最后一版才进入前向记录。"""
    target = paths.REPORTS / '明日.html'
    try:
        rec = recommend.build(day, r['summary'], r['lists'], cards, review=review,
                              rows=history_rows(), generated=generated, tracking=tracking, market_days=market_days)
        archive = paths.DATA / 'recs' / f'{day}.json'
        save = rec['forward']
        if not save and archive.is_file():
            rec = json.loads(archive.read_text(encoding='utf-8'))
        page = web_recommend.page(rec, generated=generated)
        record = json.dumps(rec, ensure_ascii=False, allow_nan=False) if save else None
        _write_text(page, target)
        if save:
            _write_text(record, archive)
    except Exception as exc:
        log(f'明日页：{exc}')
        try:
            _write_text(web._doc('明日候选', web.nav('明日') + '<main class="wrap"><h1>明日候选</h1>'
                                 f'<p>{day} 候选未生成。<a href="最新.html#lists">查看原始名单</a></p></main>'), target)
        except OSError as err:
            log(f'明日页无法更新：{err}')


def _advice(day, lists, f, picks, calendar, b, cards, summary):
    """复盘页「分析所选」的数（advice.py）；出错只记日志，复盘照发，只是没有这个面板。"""
    try:
        label, net = recommend._flow_snapshot(day, summary)
        flow = sources.FLOW_NAMES.get(_source_kind(label), '')
        for frame in lists.values():
            if frame is None or 'net_main' not in frame:
                continue
            for r in frame.itertuples():
                if r.code in net and (pd.isna(r.net_main) or not math.isclose(net[r.code], r.net_main, rel_tol=0, abs_tol=.005)):
                    net.pop(r.code)
        data = advice.build(day, f, lists, picks, calendar, b, cards, net, flow)
    except Exception as exc:
        log(f'「分析所选」的数没算出来（{type(exc).__name__}：{exc}），复盘照发')
        return None
    try:
        snap = _read_csv(paths.day_dir(day) / 'market.csv')
        if snap is not None and summary.get('day', str(day)) == str(day):
            advice.supplement(data, f, snap, load_info().set_index('code')['industry'], net, cards)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log(f'「分析所选」补充主板持仓数据失败，保留原名单：{exc}')
    return data


def write_doc_pages(generated=None) -> None:
    generated = generated or datetime.now()
    for kind in ('体检', '规则'):
        md = paths.REPORTS / f'{kind}.md'
        if md.is_file():
            _write_text(web.doc_page(kind, md.read_text(encoding='utf-8'), generated), md.with_suffix('.html'))
            _copy_out(f'{kind}.html')


def write_factor_page(log) -> bool:
    """独立的研究汇总页，未成功生成时保留上一版。"""
    if not (paths.DATA / 'track.csv').is_file() or not (paths.DATA / 'bars.csv.gz').is_file():
        log('因子研究尚缺跟踪账或日线')
        return False
    try:
        from . import factors, web_factors
        _write_text(web_factors.page(factors.build()), paths.REPORTS / '因子研究.html')
        return True
    except Exception as exc:
        log(f'因子研究页更新失败：{type(exc).__name__}: {exc}')
        return False


def write_stock_page(data, log, study=None) -> bool:
    try:
        from . import web_stock
        report = web_stock.build(data, study)
        _write_text(web_stock.page(data, report=report), paths.REPORTS / '个股分析.html')
    except Exception as exc:
        log(f'个股分析页更新失败：{type(exc).__name__}: {exc}')
        return False
    if paths.private_jobs():
        try:
            from . import dialogue
            dialogue.write(data=data, report=report)
        except Exception as exc:
            log(f'行情问答更新失败：{type(exc).__name__}: {exc}')
            return False
    return True


def write_discover_page(log) -> bool:
    """只从本机存档生成，失败时保留上次可用的页面。"""
    try:
        from . import discover, web_discover
        data = discover.build(load_info())
        if reports_only.get() and data['desk']['day'] != _live_batch()[0]:
            raise Skip('有效行情与最新复盘日期不符')
        _write_text(web_discover.page(data), paths.REPORTS / '发现.html')
    except Exception as exc:
        log(f'主板发现页更新失败：{type(exc).__name__}: {exc}')
        return False
    study = None
    if paths.private_jobs():
        try:
            from . import web_decision
            study = web_decision.build(data)
            page, brief = web_decision.page(study), web_decision.markdown(study)
            _write_text(page, paths.REPORTS / '决策.html')
            _write_text(brief, paths.REPORTS / '决策.md')
        except Exception as exc:
            log(f'发现页已更新，决策页更新失败：{type(exc).__name__}: {exc}')
            write_stock_page(data, log)
            return False
    ok = write_stock_page(data, log, study)
    if not ok or study is None or not paths.enabled('research_pages'):
        return ok
    if not reports_only.get() and not (paths.REPORTS / '最新.html').is_file():
        return ok  # 单独重出发现页时允许只有行情存档
    return refresh_local_pages(study['day'], log, after_discover=True)


def refresh_local_pages(day, log, *, after_discover=False) -> bool:
    """从本批已写好的个股页重算简报，研究页只读本机存档。"""
    if not paths.enabled('research_pages') or not paths.private_jobs():
        return True
    ok = True
    try:
        if not paths.core_only():
            from . import web_research
            web_research.write(studies=True, refresh_home=False)
    except Exception as exc:
        log(f'{day} 本机研究页更新失败：{type(exc).__name__}: {exc}')
        ok = False
    try:
        # 收盘主流程接下来会统一打包并写盘中页，此处不抢先写一份旧版本。
        marker = paths.day_dir(day) / 'published.txt'
        if (after_discover and not reports_only.get() and marker.is_file()
                and marker.read_text(encoding='utf-8') == '等盘中页'):
            return ok
        payload, pages = _live_payload()
        if payload['day'] != day or not payload['brief']['cover']['total']:
            raise Skip('复盘与个股分析缺少同日有效数据，保留原简报')
        _write_hubs(payload, pages)
        write_local_live(payload, record=False)
    except Exception as exc:
        log(f'{day} 本机简报更新失败：{type(exc).__name__}: {exc}')
        return False
    return ok


def write_history_page(packing=False, *, local_only=False) -> None:
    rows, state = history_rows(), status()
    if rows:
        # 日期版存在不等于最新版已更新；竞价插入后仍以原复盘名单的交易日为准。
        latest = paths.REPORTS / '最新.html'
        try:
            uni = _page_universe(latest.read_text(encoding='utf-8')) if latest.is_file() else {}
            rows[-1]['latest_day'] = uni.get('day') if uni else None
        except (OSError, ValueError):
            rows[-1]['latest_day'] = None
    if packing and 'online' in state:
        state['online']['note'] = '截至打包前'
    elif not packing and (paths.DATA/'online_repack.pending').exists():
        state['online'] = dict(state.get('online',{}), result='pending', msg='本机内容已更新，手机仍待重新打包发布')
    themes_ok = themes.have(date.fromisoformat(rows[-1]['day'])) if rows else None
    now = datetime.now()
    extra = []
    # 每一块单独出错时，整页照样更新。
    for name, build in (('漏档格子', lambda: run_status.day_slots(now)), ('我的挑选', user_picks.review),
                        ('人机选股', duel.review)):
        try:
            extra.append(build())
        except Exception as exc:
            log(f'历史页的{name}没算出来：{type(exc).__name__}: {exc}')
            extra.append(None)
    _write_text(web.history_page(rows, state, now, themes_ok, *extra), paths.REPORTS / '历史.html')
    if not local_only:
        _copy_out(*(f"{r['day']}.html" for r in rows if r['page']), '历史.html')


def _write_extra(day: date, calendar, traded, diagnosis, info, summary, lists, b) -> tuple[str, str]:
    """晚间补充段（市场诊断、行业资金和接力）：只进最新版，存一份给 9:26 从日期版重出最新版时插回去。
    这段算不出来或存不下都不影响复盘本身发布：记日志，两份一起留空（最新版就和日期版一样）。"""
    d = paths.day_dir(day)
    try:
        rel = relay.build(str(day), calendar, traded)
        try:
            md, html = industry_flow.sections(str(day), info.set_index('code').industry,
                                              summary.get('hot', []), publishing=summary,
                                              picks=web._merged(lists), bars=b)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log(f'行业资金未生成：{exc}')
            md, html = '行业涨跌与五日资金待核。\n\n', '<p>行业涨跌与五日资金待核。</p>'
        extra = (report.market_section(*diagnosis) + md + report.relay_section(rel),
                 web.market_section(*diagnosis) + html + relay.MARKET_SLOT + web.relay_section(rel))
        _write_text(extra[0], d / 'extra.md')
        _write_text(extra[1], d / 'extra.html')
        return extra
    except Exception as exc:
        log(f'接力段没生成（{type(exc).__name__}：{exc}），复盘照常发布')
        for ext in ('md', 'html'):
            try:
                (d / f'extra.{ext}').unlink(missing_ok=True)
            except OSError:
                pass
        return '', ''


def _read_extra(day) -> tuple[str, str]:
    """两份都在、都读得出才用；缺一份就都不用，最新版退回和日期版一样。"""
    d = paths.day_dir(day)
    try:
        return tuple((d / f'extra.{ext}').read_text(encoding='utf-8') for ext in ('md', 'html'))
    except (OSError, UnicodeDecodeError):
        return '', ''


def _latest(text: str, page: str) -> None:
    for name, body in (('最新.md', text), ('最新.html', page)):
        _write_text(body, paths.REPORTS / name)
    _copy_out('最新.md', '最新.html')


def _copy_out(*names: str) -> None:
    target = paths.copy_dir()
    if not target or target.resolve() == paths.REPORTS.resolve():
        return
    available = {name for name in web.COPY_PAGES if (paths.REPORTS / name).is_file()}
    for name in names:
        try:
            text = (paths.REPORTS / name).read_text(encoding='utf-8')
            if name == '历史.html':
                text = web_history.shared(text)
            if name.endswith('.html'):
                text = web.copy_page(text, available)
            _write_text(text, target / name)
        except (OSError, UnicodeError) as exc:
            log(f'复制 {name} 到 {target} 失败：{exc}')


def _request_refresh():
    if pending_refresh.get() is None:
        refresh_live()
    else:
        pending_refresh.set(True)


def _pages():
    from . import web_factors, web_stock

    pages = {}
    for kind, name in (('复盘', '最新'), ('每日精选', '每日精选'), ('历史', '历史'), ('体检', '体检'), ('规则', '规则'), ('模拟', '模拟'),
                       ('因子', '因子研究'), ('发现', '发现'), ('个股分析', '个股分析')):
        path = paths.REPORTS / f'{name}.html'
        if path.is_file():
            text = path.read_text(encoding='utf-8')
            if kind == '历史':
                text = web_history.shared(text)
            elif kind == '因子':
                text = web_factors.shared(text)
            elif kind == '个股分析':
                text = web_stock.shared(text)
            pages[kind] = text
    return pages


def _live_batch():
    summaries = sorted(paths.DAILY.glob('????-??-??/summary.json'))[-2:]
    latest_day = summaries[-1].parent.name if summaries else ''
    if any(p.parent.name > latest_day for p in paths.DAILY.glob('????-??-??/published.txt')):
        raise Skip('新一批复盘还没有摘要，暂缓打包')
    if not summaries:
        return '', ()
    directory = summaries[-1].parent
    marker = directory/'published.txt'
    files = [*summaries, directory/'picks.csv', paths.REPORTS/f'{directory.name}.html', paths.REPORTS/'最新.html']
    if marker.is_file():
        files.append(marker)
        if marker.read_text(encoding='utf-8') not in ('已发布', '等盘中页'):
            raise Skip('复盘待发布，暂缓打包')
    if not all(p.is_file() for p in files):
        raise Skip('名单或复盘页面不全，暂缓打包')
    return directory.name, tuple((p, p.stat().st_mtime_ns) for p in files)


def write_local_live(data: dict, *, record=True) -> None:
    """盘中才知道浏览器选了谁，本机页预带主板的昨低折算依据。"""
    base = {}
    if data['day']:
        market = sources.saved_table(paths.day_dir(data['day']) / 'market.csv', require_date=True)
        if record and not reports_only.get() and market is not None and {'preclose', 'close', 'volume'} <= set(market) and datetime.now().hour >= 15:
            try:
                brief.record(data.get('brief'), market, _write_text, date.today())
            except (OSError, ValueError, KeyError, TypeError) as exc:
                log(f'简报事后对照缺档：{exc}')
        if market is not None and {'low', 'close', 'volume', 'name'} <= set(market):
            for col in ('low', 'close', 'volume'):
                market[col] = pd.to_numeric(market[col], errors='coerce')
            base = {r.code: [r.low, r.close, r.name] for r in market.itertuples()
                    if 0 < r.low <= r.close < math.inf and r.volume > 0
                    and isinstance(r.name, str) and board.tradable_name(r.name)}
    research = paths.enabled('research_pages') and (paths.REPORTS/'AI研究.html').is_file()
    local = {k:v for k,v in data.items() if k not in ('entry','channels')}
    _write_text(live.page({**local, 'watchBase': base}, research=research), paths.REPORTS / '盘中.html')


class MissingResearch(Skip):
    """手机扩展栏目尚不完整。"""


def _live_payload(*, core_only=False):
    """离线迁移和线上发布使用同一套批次核对。"""
    batch = _live_batch()
    pages = _pages()
    recovered = sorted(paths.REPORTS.glob('????-??-??-事后复盘.html'))
    if paths.core_only() and paths.enabled('research_pages') and batch[0]:
        for key in online.RESEARCH_CHANNELS:
            if key == '事后复盘' and not recovered:
                continue
            page = recovered[-1] if key == '事后复盘' else paths.REPORTS/f'{key}.html'
            try:
                text = page.read_text(encoding='utf-8')
            except (OSError, UnicodeError):
                continue
            if text.strip():
                pages[key] = text
    elif not core_only and paths.enabled('research_pages') and batch[0] and (recovered or paths.HOME != paths.ROOT):
        if not recovered:
            raise MissingResearch('缺少手机研究栏目：事后复盘')
        for key,file in zip(online.RESEARCH_CHANNELS,('决策.html','AI研究.html',recovered[-1].name)):
            try:
                pages[key] = (paths.REPORTS/file).read_text('utf8')
            except (OSError,UnicodeError) as exc:
                raise MissingResearch(f'缺少手机研究栏目：{key}') from exc
            if not pages[key].strip():
                raise MissingResearch(f'手机研究栏目为空：{key}')
    data = live_data(pages)
    if '事后复盘' in pages:
        data['recoveredDay'] = date.fromisoformat(recovered[-1].name[:10]).isoformat()
    if 'AI研究' in pages:
        data['ranking'] = _home_ranking(pages['AI研究'], data['day'], data['lists'])
    if batch[0]:
        plain = (paths.REPORTS/f'{batch[0]}.html').read_text(encoding='utf-8')
        latest = pages.get('复盘', '')

        def same_batch(archive):
            if latest == archive:
                return True
            head, slot, tail = archive.partition(web.AUCTION_SLOT)
            auction = latest[len(head):len(latest)-len(tail)]
            return bool(slot and latest.startswith(head) and latest.endswith(tail)
                        and auction.startswith('<section id="auction"') and auction.endswith('</section>'))
        # 最新版 = 日期版（+ 晚间补充段）（+ 今早竞价段）；补充段的缓存丢了也认得不带它的那一版
        # 网页只比 extra.html（extra.md 丢了不影响已发布的网页）
        extra_html = paths.day_dir(batch[0]) / 'extra.html'
        try:
            extra_html = extra_html.read_text(encoding='utf-8') if extra_html.is_file() else ''
        except (OSError, UnicodeDecodeError):
            extra_html = ''
        if not any(same_batch(a) for a in (relay.insert_html(plain, extra_html), plain)):
            raise Skip('名单与最新复盘不属同一批，暂缓打包')
        from . import web_hubs
        pages.update(web_hubs.build(data, pages, _summaries(batch[0], 3)))
        data.update(entry='今天', channels=list(pages), pages_v=_pages_version(pages))
    if batch != _live_batch() or data['day'] != batch[0]:
        raise Skip('打包期间复盘已更新，暂缓打包')
    return data, pages


def _pages_version(pages):
    payload = json.dumps(pages, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(payload).hexdigest()[:16] if pages else ''


def _write_hubs(data, pages):
    from . import web_hubs
    if not data['day']:
        pages = web_hubs.build(data, pages, [])
    for name in web.HUBS:
        _write_text(pages[name], paths.REPORTS/f'{name}.html')


def _home_ranking(page, day, lists):
    """首页沿用同一批研究页已核对的顺序，不携带历史、账户和原始回执。"""
    try:
        records = page.split('<script type="application/json" id="records">', 1)[1].split('</script>', 1)[0]
        item = json.loads(records)[day]
        scan = item['scout']
        result = {'target': item['target'], 'scan': None, 'rows': []}
        if scan['mode'] == 'seal':
            plans = scan['eligibility']['plans']
            result['scan'] = dict(mode='seal', eligibility=scan['eligibility'], invalid=scan['invalid'],
                                  changed=scan['changed'], states={c: {'ready': scan['states'][c]['ready']} for c in plans},
                                  candidates=[{k: r[k] for k in ('code', 'name', 'industry', 'group', 'reason', 'risk')}
                                              for r in scan['candidates'] if r['code'] in plans])
        watch = item.get('shortlist') or {}
        quotes = {r['code']: (r['name'], r['close']) for r in lists}
        if (watch.get('replay') is False and watch['count'] == len(quotes)
                and all(quotes.get(r['code']) == (r['name'], r['close']) for r in watch['rows'])):
            result.update(rows=watch['rows'], count=watch['count'], source=watch['source'])
        return result
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return None


def refresh_night(day: str, mode='refresh') -> bool:
    """只重出聚合页，复用收盘批次；不重写历史页时间、收盘标记或简报封存。"""
    if not (paths.core_only() and paths.private_jobs() and paths.enabled('publish')) or paths.paused(day):
        return False
    if mode == 'pending':
        return online.retry_committed(day, log)
    data, pages = _live_payload()
    if data['day'] != day:
        raise Skip('夜间同步缺当日复盘，保留已发布批次')
    _write_hubs(data, pages)
    return online.publish(data, log, pages=pages, only_changed=True)


def refresh_live() -> bool:
    """本地状态已就绪，再打包栏目；线上推送结果只能留待下一包展示。"""
    try:
        write_history_page(packing=True, local_only=True)
    except Exception as exc:
        log(f'刷新历史页失败：{exc}')
    if paths.PUSH_ENABLED and paths.SITE_KEY.is_file():
        (paths.DATA/'online_repack.pending').touch()
    research_error = ''
    try:
        try:
            data, pages = _live_payload()
        except MissingResearch as exc:
            research_error = str(exc)
            data, pages = _live_payload(core_only=True)
    except (Skip, ValueError, KeyError) as exc:
        log(str(exc))
        return False
    _write_hubs(data, pages)
    write_local_live(data)
    if not reports_only.get() and datetime.now().hour >= 15:
        try:
            brief.seal_value(data.get('brief'), pages.get('个股分析', ''), _write_text, date.today())
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log(f'价值简报版本未保存：{exc}')
    if paths.copy_dir():
        _copy_out(*(p.name for p in paths.REPORTS.glob('????-??-??.html') if (paths.day_dir(p.stem) / 'summary.json').is_file()),
                  *(name for name in web.COPY_PAGES if (paths.REPORTS / name).is_file()))
    marker = paths.DAILY/data['day']/'published.txt'
    if data['day'] and marker.is_file() and marker.read_text(encoding='utf-8') == '等盘中页':
        _write_text('已发布',marker)
    if research_error:
        return online._finished(log,'error',research_error+'，本机已刷新，手机待更新')
    return online.publish(data, log, pages=pages)


LIVE_SUMMARY = ('day', 'mood', 'zt', 'zb', 'dt', 'zb_rate', 'y_zt_avg')   # 盘中页拿来和收盘比的几项
NOTE_SLOTS = {'noon': '午休', 'close': '收盘后'}


def _plain(v):
    # JSON 写不了 NaN（浏览器的 JSON.parse 会报错），换成 null
    return None if isinstance(v, float) and not math.isfinite(v) else v


def _page_universe(page):
    _, marker, tail = page.partition('<script type="application/json" id="universe">')
    if not marker:
        return None
    uni = json.loads(tail.partition('</script>')[0])
    return uni if isinstance(uni, dict) else {}


def _check_picks(picks, day, page):
    if (not {'code', 'name', 'list', 'close', 'boards'} <= set(picks)
            or picks.duplicated(['list', 'code']).any() or not picks['list'].isin(report.LIST_TITLES).all()
            or not picks.code.fillna('').map(board.is_main).all() or picks.name.isna().any()
            or not pd.to_numeric(picks.close, errors='coerce').between(0, math.inf, inclusive='neither').all()):
        raise Skip('名单有缺列、重复或无效行情，暂缓使用')
    levels = pd.to_numeric(picks.boards.dropna(), errors='coerce')
    if not (levels.ge(0) & levels.mod(1).eq(0)).all():
        raise Skip('名单板数无效，暂缓使用')
    # 日期版和最新版可能一致，但竞价、盘中单独读取的 CSV 已截断或被换过。
    uni = _page_universe(page)
    if uni is not None:
        groups = picks.groupby('list').code.agg(list).to_dict()
        if uni.get('day') != str(day) or uni.get('lists') != groups:
            raise Skip('名单与网页复盘不属同一批，暂缓使用')


def _prior_picks(day):
    # 前一日的回调、突破也要和日期版逐榜核对，不能把截断的 CSV 当作退出。
    try:
        picks = _read_csv(paths.day_dir(day) / 'picks.csv')
        page = (paths.REPORTS / f'{day}.html').read_text(encoding='utf-8')
        if picks is None or _page_universe(page) is None:
            return None
        _check_picks(picks, day, page)
    except (OSError, ValueError, Skip):
        return None
    return picks[['code', 'name', 'list']].to_dict('records')


def live_data(pages=None) -> dict:
    """盘中页的数据（见 live.page）：最近一次复盘的名单、最近两次复盘的情绪、agent 的点评。"""
    from . import plan_review

    done = sorted(p.parent.name for p in paths.DAILY.glob('????-??-??/summary.json'))[-20:]
    days = [json.loads((paths.DAILY / d / 'summary.json').read_text(encoding='utf-8')) for d in done]
    if any(not isinstance(s, dict) or s.get('day', d) != d for d, s in zip(done, days)):
        raise Skip('复盘摘要与交易日不符，暂缓打包')
    day = done[-1] if done else ''
    f = paths.DAILY / day / 'picks.csv'
    picks = _read_csv(f) if day else None
    pages = _pages() if pages is None else pages
    if picks is not None:
        _check_picks(picks, day, pages.get('复盘', ''))
    lists = [] if picks is None else [
        {'code': r.code, 'name': r.name, 'list': r.list, 'boards': int(r.boards) if r.boards == r.boards else 0,
         'close': _plain(round(float(r.close), 2)),
         **{k: _plain(getattr(r, k, None)) for k in ('pct', 'net_am', 'net_pm', 'net_main')},
         'amount': _plain(float(getattr(r, 'amount', 'nan'))),     # 成交额（元），盘中页 9:25 算竞价成交占比
         **{k: _plain(getattr(r,k,None)) or '' for k in ('reason','top_concept','industry')}} for r in picks.itertuples()]
    spec = frozen.load()
    summary = days[-1] if days else {}
    for item in lists:
        extra = frozen.trigger(spec, item['list'], summary.get('mood'), item['close'],
                               'top' if item['list']=='ladder' and item['boards']==summary.get('top_boards') else 0)
        if extra:
            item['trigger'] = extra
    try:
        # 只取事前公开版；个人锁定记录由各设备自己匹配。
        plans = plan_review.batch(day) if day else None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log(f'盘中计划核验缺档：{exc}')
        plans = dict(day=day, issue='原计划或行情档无法读取')
    batch = brief.build(day, lists, summary, pages.get('个股分析', ''), complete=picks is not None)
    if batch and summary.get('day') and picks is not None:
        prior = days[-2] if len(days) > 1 and done[-2] == summary.get('previous_day') else None
        earlier = _prior_picks(done[-2]) if prior else None
        batch['comparison'] = brief.compare(summary, prior, lists, earlier, batch['industries'])
        batch['funds'] = brief.funds(summary, lists)
        previous = batch['comparison']['previous']
        if previous and batch['comparison']['changes'] is not None:
            try:
                batch['replay'] = brief.replay(previous, day, earlier)
            except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
                log(f'简报前日事件回放待核：{exc}')
    return {'day': day, 'pages_v': _pages_version(pages), 'made': f'{datetime.fromtimestamp(f.stat().st_mtime):%m-%d %H:%M}' if picks is not None else '',
            'planReview': plans,
            'brief': batch,
            'turnover': [[d, _plain(report.market_amount(s))] for d, s in zip(done, days)],
            'lists': lists, 'days': [{k: _plain(s.get(k)) for k in LIVE_SUMMARY} for s in days[-2:]], 'notes': _notes()}


def _notes() -> dict:
    return json.loads(paths.NOTES.read_text(encoding='utf-8')) if paths.NOTES.exists() else {'day': '', 'items': []}


def add_note(slot: str, text: str, now: datetime | None = None) -> None:
    """agent 的点评（slot 是 NOTE_SLOTS 的键）。同一天同一时段再写就换掉；到了新的一天只留新的。"""
    now = now or datetime.now()
    text = text.strip()
    if not text:
        raise ValueError('点评是空的')
    day = now.date()
    try:
        # 多查前两周：能查到近期交易日、却没有今天，才是日历确认了休市。
        days = sources.trade_days(day - timedelta(days=14), day)
    except Exception:
        days = []
    covered = getattr(days,'covered_through',max(days,default=None))
    if covered and covered >= day and day not in days:
        raise Skip(f'{day} 不是交易日，不写点评')
    evidence = ('auction.csv', 'auction_picks.csv', 'midday.csv', 'market.csv', 'summary.json', 'picks.csv')
    if day not in days and not any((paths.day_dir(day) / name).is_file() for name in evidence):
        raise ValueError(f'{day} 交易日历不可用，且没有当天的竞价、午间或盘后数据，不写点评')
    old, day = _notes(), str(day)
    items = [it for it in old['items'] if old['day'] == day and it['slot'] != NOTE_SLOTS[slot]]
    item = {'slot': NOTE_SLOTS[slot], 'at': f'{now:%H:%M}', 'text': text}
    summary = paths.day_dir(day) / 'summary.json'
    if slot == 'close' and summary.is_file():
        # 写收盘点评时看到的复盘数：18:00 重做以后数变了，盘中页在这条点评旁边标出来
        s = json.loads(summary.read_text(encoding='utf-8'))
        if s.get('day') != day or (summary.parent/'rebuild_snapshot.pending').exists():
            raise Skip('复盘摘要日期或重算待核，不写收盘点评')
        item['seen'] = {k: _plain(s.get(k)) for k in LIVE_SUMMARY if k != 'day'}
    items.append(item)
    items.sort(key=lambda it: it['at'], reverse=True)    # 新的在上面
    _write_text(json.dumps({'day': day, 'items': items}, ensure_ascii=False, indent=1), paths.NOTES)
    log(f'点评（{NOTE_SLOTS[slot]}）已写入，{len(text)} 字')
    _request_refresh()


def _write_snapshot(frame, csv_path, source_path, source):
    # 两个文件不能一次替换。跨口径时先标待确认，中途被打断也不会拿异源资金相减。
    previous = source_path.read_text(encoding='utf-8').strip() if source_path.is_file() else ''
    if _source_kind(previous) != _source_kind(source):
        _write_text(SOURCE_PENDING, source_path)
    _write_csv(frame, csv_path)
    if csv_path.name == 'midday.csv':
        # 午间 CSV 沿用原五列。把已核交易日与这份文件绑定，防止错放到另一天。
        digest = hashlib.sha256(csv_path.read_bytes()).hexdigest()
        _write_text(f'{csv_path.parent.name} {digest}', csv_path.with_suffix('.sha256'))
    _write_text(source, source_path)
    if csv_path.name in ('market.csv', 'midday.csv'):
        # 收盘和午间两批的落档时刻只证明收到，不代替资金供应商的发布时间。
        receipt = dict(source=source, received=datetime.now().astimezone().isoformat(),
                       sha256=hashlib.sha256(csv_path.read_bytes()).hexdigest())
        _write_text(json.dumps(receipt, ensure_ascii=False), csv_path.with_suffix('.receipt.json'))


def _flow_sources(directory, snap):
    close_source = _source_kind(_saved_source(directory, snap))
    midday_source = _source_kind(_saved_source(directory, None, midday=True))
    return dict(close_source=close_source, midday_source=midday_source)


def _snapshot_rows(directory, *, midday=False, require_date=True):
    path = directory / ('midday.csv' if midday else 'market.csv')
    frame = sources.saved_table(path, require_date=require_date, log=log)
    return None if frame is None or frame.empty else frame


def _saved_snapshot(directory, *, midday=False):
    frame = _snapshot_rows(directory, midday=midday, require_date=not midday)
    if frame is None:
        return None, ''
    # 先清掉非法数；来源待确认的原始数仍留在存档，不能用于回补。
    frame['net_main'] = pd.to_numeric(frame.get('net_main'), errors='coerce')
    frame['net_main'] = frame.net_main.replace([float('inf'), -float('inf')], float('nan'))
    return frame, _saved_source(directory, frame, midday=midday)


def _best_snapshot(snap, src, saved, saved_label, typical, *, closing=True):
    """同日同一时段：行情取并集，净额只在同一来源内补缺，覆盖相同时优先东财。"""
    # 在资金择优之前记住行情来源。缺净额不能证明这只股票是腾讯补的。
    qq_codes = set(snap.attrs.get('qq_codes', () if src == '东财' else snap.code))
    added = len(qq_codes)
    mixed = False
    if saved is not None:
        old = _source_kind(saved_label)
        if saved is snap:
            return saved, old, saved_label
        flows = {key: {} for key in sources.FLOW_NAMES}
        if src in flows:
            flows[src] = sources.flow_values(snap.set_index('code'), src).dropna().to_dict()
        if 'other_flow' in snap.attrs:
            other, values = snap.attrs['other_flow']
            flows[other] = values.copy()
        if old in flows:
            saved_net = sources.flow_values(saved.set_index('code'), old)
            flows[old].update(saved_net.dropna().to_dict())
        em, sina = flows['东财'], flows[sources.SINA_SOURCE]
        if em or sina:
            names = saved.set_index('code').name.combine_first(snap.set_index('code').name)
            prior = set(saved.code) if old == '东财' and saved_net.notna().all() else None
            src = _choose_flow(names, em, sina, snap.attrs.get('flow_typical', typical), closing=closing, prior=prior)
        elif not old and 'net_main' in saved and saved.net_main.notna().any():
            # 来源丢失时保留原始文件供核实，不能用纯行情抹掉净额或给它补写东财标签。
            return saved, old, saved_label
        extra = snap[~snap.code.isin(saved.code)]
        if src == old and extra.empty and (src not in flows or len(flows[src]) == saved.net_main.count()):
            return saved, old, saved_label
        if src == old:
            added = len(qq_codes.intersection(extra.code))
            if old == '东财' and '（腾讯补 ' in saved_label:
                added += int(saved_label.split('（腾讯补 ')[1].split(' ')[0])
            elif old == sources.SINA_SOURCE:
                if saved_label == sources.MIXED_SINA_SOURCE:
                    mixed = True
                elif saved_label != sources.EM_SINA_SOURCE:
                    added += len(saved)
            snap = pd.concat([saved, extra], ignore_index=True) if len(extra) else saved.copy()
        else:
            missing = saved[~saved.code.isin(snap.code)]
            if len(missing):
                if saved_label in (sources.QQ_SOURCE, sources.SINA_SOURCE):
                    added += len(missing)
                elif saved_label == sources.MIXED_SINA_SOURCE or '腾讯补' in saved_label:
                    mixed = True
                snap = pd.concat([snap, missing], ignore_index=True)
        if src in flows:
            snap = snap.assign(net_main=snap.code.map(flows[src]))
    label = src
    if src == '东财' and added:
        label = f'东财（腾讯补 {added} 只）'
    elif src == sources.SINA_SOURCE:
        if mixed or 0 < added < len(snap):
            label = sources.MIXED_SINA_SOURCE
        elif not added:
            label = sources.EM_SINA_SOURCE
    return snap, src, label


def _has_pools(day: date) -> bool:
    d = paths.day_dir(day)
    return all(_cached_pool(d,k) is not None for k in ('zt','zb','dt','yzt'))


def _previous(before,calendar):
    local = [date.fromisoformat(p.parent.name) for p in paths.DAILY.glob('????-??-??/summary.json') if p.parent.name < str(before)]
    return max([*local, *(d for d in calendar if d < before)],default=None)


def _catch_up(before: date, pools_too: bool = False, *, deadline=None) -> date | None:
    """before 之前两周内没整理过的交易日（那几天电脑没开），用涨停池历史和本地日线补上。

    pools_too：当时没取到涨停池或炸板池的日子也重做一遍。涨停池重取还不完整时，
    按下一个交易日的昨日涨停池重建（见 _pools）。返回日历里的上一个交易日，供竞价对照。
    """
    calendar = sources.trade_days(before - timedelta(days=14), before - timedelta(days=1))
    days = []
    for d in calendar:
        summary = paths.day_dir(d) / 'summary.json'
        if (paths.HOME != paths.ROOT and paths.enabled('formal') and not summary.exists()
                and not (summary.parent/'market.csv').is_file()):
            log(f'{d} 缺正式行情原件，保留缺档，历史日线仅供研究')
            continue
        if not summary.exists() or (pools_too and (not _has_pools(d) or
                                    json.loads(summary.read_text(encoding='utf-8')).get('pool_missing'))):
            days.append(d)
    if days:
        _reprocess(days,deadline=deadline,calendar=[*calendar,before])
    return _previous(before,calendar)


def _reprocess(days: list[date], *, deadline=None, calendar=()) -> list[date]:
    """用存下的快照、午间数据和本地日线把这些天整理一遍（池子重取），发布最后一天。

    这次已经有一天没取全涨停池、炸板池时，后面整理过、只缺池子的日子留到下次：接口多半还没好，
    请求超时的话每天要好几分钟，会拖住当天的复盘。没整理过的日子照样整理。
    """
    b = ensure_bars(days[-1],deadline=deadline)
    f = _features(b)
    done, stuck, later = [], False, 0
    for d in days:
        if deadline is not None and monotonic() >= deadline:
            log(f'补历史到时，{d} 起下次继续')
            break
        again = (paths.day_dir(d) / 'summary.json').exists()
        next_yzt = next((paths.day_dir(k)/'yzt.csv' for k in calendar if k>d),None)
        if again and stuck and not (not (paths.day_dir(d)/'zt.csv').exists() and next_yzt and next_yzt.is_file()):
            later += 1
            continue
        if str(d) not in set(f['date']):
            log(f'{d} 本地没有日线，补不了')
            continue
        pools = _pools(d,f,missing_only=True)
        r = process_day(d, f, _saved_snapshot(paths.day_dir(d))[0], _saved_snapshot(paths.day_dir(d), midday=True)[0],
                        pools, calendar=calendar)
        done.append((d, r))
        miss = ''
        if not (paths.day_dir(d) / 'zt.csv').is_file():
            miss = '，涨停池没取到，按日线推算'
        elif not (paths.day_dir(d) / 'zb.csv').is_file():
            miss = '，炸板池没取到，情绪不明'
        stuck = stuck or not _has_pools(d)
        log(f"{'重做' if again else '补上没整理的'} {d}：情绪{r['summary']['mood']}，涨停{r['summary']['zt']}{miss}")
    if later:
        log(f'涨停池或炸板池仍有缺失，另外 {later} 天缺池子的日子下次盘后再重做')
    if done:
        publish(done[-1][0], done[-1][1], f, b)
    return [d for d, _ in done]


def _evening_cache(now, day, b):
    # 香港在独立的低优先级时段重建相似日，不占用收盘发布及模拟封包窗口。
    if day != now.date() or now.hour < 18 or paths.core_only() or (paths.HOME != paths.ROOT and paths.enabled('resource_jobs')):
        return False
    try:
        if regime.stale(day, bars.dates(b)):
            regime.rebuild(log=log)
            return True
    except Exception as exc:
        log(f'晚间相似日缓存重算失败，保留原缓存：{exc}')
    return False


def _record_themes(day: date) -> bool:
    """记当天和前两周没记上的题材（themes.py）；放在「已经整理过」的判断之前，18:00 那次还能补。"""
    recent = sorted(date.fromisoformat(p.parent.name) for p in paths.DAILY.glob('????-??-??/summary.json')
                    if p.parent.name >= str(day - timedelta(days=14)) and p.parent.name < str(day))
    had = themes.have(day)
    try:
        themes.record_days([day, *recent], log)
    except Exception as exc:
        log(f'记题材出错（{type(exc).__name__}：{exc}），不影响复盘')
    return not had and themes.have(day)


def _close_indices(day, today):
    if day != today:
        return _INDICES_UNSET
    try:
        return sources.index_quotes(day)
    except Exception as exc:
        log(f'{day} 腾讯指数没取到（{type(exc).__name__}：{exc}）')
        return None


def close(force: bool = False, now: datetime | None = None) -> date:
    as_of = now
    now = now or datetime.now()
    today = paths.day_dir(now.date())
    saved, saved_label = _saved_snapshot(today)
    finished = (today/'summary.json').is_file()
    previous = json.loads((today/'summary.json').read_text(encoding='utf-8')) if finished and not force else {}
    marker = today/'published.txt'
    interrupted = finished and (not marker.is_file() or marker.read_text(encoding='utf-8') != '已发布')
    late_theme = finished and _record_themes(now.date())
    typical = len(load_info()) or MIN_SNAPSHOT
    complete = (_source_kind(saved_label) == '东财' and saved is not None and len(saved) >= .95*typical
                and saved.net_main.notna().all())
    repaired = (finished and not force and paths.BARS.is_file()
                and paths.BARS.stat().st_mtime_ns > (today/'summary.json').stat().st_mtime_ns)
    local_only = saved is not None and _source_kind(saved_label) and (interrupted or late_theme or (not force and complete)
                  or (repaired and not previous.get('partial_snapshot') and len(saved) >= .95*typical))
    if local_only:
        snap, src = saved, _source_kind(saved_label)
    else:
        try:
            snap, src = take_snapshot(now.date(), True, CLOSE_WINDOW, saved, as_of)
        except (OSError, ValueError, RuntimeError) as exc:
            if not (finished and now.hour >= 18 and _source_kind(saved_label) and saved is not None
                    and len(saved) >= typical / 2):
                raise
            log(f'{now.date()} 升级快照失败（{exc}），用当天已存的{saved_label}快照继续补档')
            snap, src = saved, _source_kind(saved_label)
    day = _data_day(snap)
    if day < now.date() and saved is not None:
        log(f'新快照只有 {day} 的行情，沿用 {now.date()} 已存快照（{saved_label}）')
        day, snap, src = now.date(), saved, _source_kind(saved_label)
    if day == now.date() and now.time() < time(15, 0):
        _catch_up(day)
        raise Skip('还没收盘，15:00 之后再跑')
    d = paths.day_dir(day)
    if day != now.date():
        saved, saved_label = _saved_snapshot(d)
    snap, src, label = _best_snapshot(snap, src, saved, saved_label, typical)
    use_saved = snap is saved
    day_bars = bars.from_snapshot(snap, day, log=log)
    if day_bars.empty:
        raise ValueError(f'{day} 收盘快照没有可核实的日线，保留原归档')
    # 旧复盘仍标已发布时，更换快照要从更新 info 和日线开始重做。
    rebuild = d / 'rebuild_snapshot.pending'
    if not use_saved:
        if (d/'summary.json').exists():
            _write_text('待重算', rebuild)
        _write_snapshot(snap, d/'market.csv', d/'source.txt', label or src)
    if (d/'summary.json').is_file() and day != now.date():
        late_theme = _record_themes(day)
    if (d / 'summary.json').exists() and not force:
        if use_saved and not rebuild.exists():
            reasons = []
            if d != today:
                previous = json.loads((d/'summary.json').read_text(encoding='utf-8'))
            if not _has_pools(day) or previous.get('pool_missing'):
                reasons.append('池子没取全')
            if interrupted or not run_status.close_archive(str(day), lambda _: True)[0]:
                reasons.append('报告没生成')
            if src == sources.SINA_SOURCE:
                live = snap.loc[snap.name.fillna('').map(board.tradable_name)]
                if previous.get('flow_count') != recap.checked_flow(live.net_main, live.amount).count():
                    reasons.append('按成交额重核新浪净额')
            if late_theme:
                reasons.append('当天题材刚补上')
            b = bars.load()
            if day == now.date() and now.hour >= 18 and _evening_cache(now, day, b):
                reasons.append('相似日缓存已更新')
            if previous.get('frozen_error'):
                reasons.append('冻结账没记上')
            repairing = (previous.get('missing_bar_days') or (paths.DATA/'bar_repair.json').is_file()
                         or (paths.BARS.is_file() and paths.BARS.stat().st_mtime_ns > (d/'summary.json').stat().st_mtime_ns)
                         or b.loc[b.date == str(day), 'adj'].isna().any())
            if repairing:
                reasons.append('补缺少的日线')
                b = ensure_bars(day,repair_short=True)
            if not reasons:
                raise Skip(f'{day} 已经整理过')
            log(f"{day} {'，'.join(reasons)}，用存下的快照重做")
            f = _features(b)
            pools = _pools(day,f,missing_only=True)
            if repairing:
                calendar = b.attrs['calendar']
            elif previous.get('previous_day'):
                calendar = [date.fromisoformat(previous['previous_day'])]
            else:
                calendar = sources.trade_days(day-timedelta(days=14),day)
            r = process_day(day, f, snap, _saved_snapshot(d, midday=True)[0], pools, calendar=calendar,
                            indices=_close_indices(day, now.date()))
            publish(day,r,f,b)
            return day
    log(f'收盘复盘 {day}，快照 {len(snap)} 只（{label or src}）')
    _update_info(snap,day=day)
    pools = _pools(day,None,missing_only=True)
    if not finished:
        _record_themes(day)
    deadline = monotonic()+900
    b = ensure_bars(day - timedelta(days=1),deadline=deadline,repair_short=True)
    calendar = b.attrs['calendar']; evidence = b.attrs.pop('traded')
    b = bars.upsert(b, day_bars, calendar=calendar, traded=evidence)
    bars.save(b)
    if monotonic() < deadline:
        token = repair_deadline.set(deadline)
        try:
            _catch_up(day,pools_too=True,deadline=deadline)
        finally:
            repair_deadline.reset(token)
        b = bars.load()  # 补旧日可能刚补进缺的日线
    _evening_cache(now, day, b)
    f = _features(b)
    mid = _saved_snapshot(d, midday=True)[0]
    r = process_day(day, f, snap, mid, pools, calendar=calendar, indices=_close_indices(day, now.date()))
    publish(day, r, f, b)
    rebuild.unlink(missing_ok=True)
    s = r['summary']
    log(f"完成：情绪{s['mood']}，涨停{s['zt']}，首板{len(r['lists']['first'])}，"
        f"回调{len(r['lists']['pullback'])}，突破{len(r['lists']['breakout'])}")
    return day


AUCTION_WINDOW = ('092500', '093000')


def midday(now: datetime | None = None, *, clock=datetime.now) -> date:
    now = now or clock()
    if not time(11, 30) <= now.time() < time(13, 0):
        raise Skip('午间快照只在 11:30–13:00 之间取')
    d = paths.day_dir(now.date())
    saved, saved_label = _saved_snapshot(d, midday=True)
    snap, src = take_snapshot(now.date(), True, MIDDAY_WINDOW, saved, now)
    if clock() >= datetime.combine(now.date(),time(13)):
        raise Skip('午间快照 13:00 以后才取完，跳过')
    day = _data_day(snap)
    if day != now.date():
        raise Skip('今天不是交易日')
    expected = len(load_info())
    snap, src, label = _best_snapshot(snap, src, saved, saved_label, expected, closing=False)
    if src not in sources.FLOW_NAMES or not snap.net_main.notna().any():
        raise Skip('东财不可用，午间没有主力资金数据，跳过')
    if snap is not saved:
        _write_snapshot(snap[['code', 'name', 'pct', 'amount', 'net_main']], d/'midday.csv', d/'midday_source.txt', label)
    else:
        log(f'{day} 午间沿用已存快照（{label}）')
    net = snap.loc[snap['name'].map(board.tradable_name), 'net_main']
    # 快照只回来一部分时（东财半包、腾讯又失败）不能把这部分的和说成主板合计，门槛和 take_snapshot 一样
    full = bool(expected) and len(snap) >= .95 * expected   # 没有资料表就不知道平常多少只，不报合计
    amount = f'{net.sum() / 1e8:+.1f} 亿' if src == '东财' and full and len(net) and net.notna().all() else '—'
    log(f'午间快照 {day}：{len(snap)} 只（{label}），主板主力净额 {amount}')
    if paths.private_jobs() and (paths.REPORTS / '盘中.html').is_file():
        try:
            write_local_live(live_data())
        except Exception as exc:
            log(f'午间计划核验刷新失败：{exc}')
    return day


def auction(now: datetime | None = None, *, clock=datetime.now) -> date:
    now = now or clock()
    if not time(9, 25) <= now.time() < time(9, 30):
        raise Skip('竞价结果只在 9:25–9:30 之间取')
    # 东财只给交易日、不给秒；腾讯备用带报价时刻，9:25 前的是虚拟价、9:30 后混进连续竞价，都不收
    snap, src = take_snapshot(now.date(), False, qq_window=AUCTION_WINDOW)
    if clock() >= datetime.combine(now.date(), time(9, 30)):
        raise Skip('竞价数据 9:30 以后才取完，可能混进开盘后的成交，今天不出竞价表')
    day = _data_day(snap)
    if day != now.date():
        raise Skip('今天不是交易日')
    _write_csv(snap[['code', 'name', 'pct', 'close', 'amount']], paths.day_dir(day) / 'auction.csv')
    _publish_auction(day, snap, src)
    _request_refresh()
    return day


def _saved_auction_limits(target, rows):
    # 竞价快照未存昨收。只复用同一批对照表，不拿开盘后的行情倒推。
    if not target.is_file() or target.stat().st_mtime_ns < (target.parent / 'auction.csv').stat().st_mtime_ns:
        return None
    fields = ['list', 'code', 'name', 'pct', 'amount']
    try:
        saved = _read_csv(target)
        if (saved[fields].equals(rows[fields].reset_index(drop=True))
                and saved.at_limit.dropna().map(lambda x: isinstance(x, bool)).all()
                and saved.groupby('code').at_limit.nunique(dropna=False).le(1).all()):
            return saved.drop_duplicates('code').set_index('code').at_limit
    except (KeyError, ValueError, AttributeError) as exc:
        log(f'原竞价涨停标记无法核对：{exc}')
    return None


def _publish_auction(day, snap, src, *, recover=False):
    """只用当时取得的竞价报价恢复对照表，不用开盘后的行情补价。"""
    weekday = day - timedelta(days=1)
    while weekday.weekday() >= 5:
        weekday -= timedelta(days=1)
    if (paths.day_dir(weekday) / 'summary.json').is_file():
        prev = weekday
    else:
        try:
            calendar = sources.trade_days(day - timedelta(days=14), weekday)
        except (OSError, ValueError) as exc:
            raise Skip(f'无法确认相邻的上一个交易日，已保留原始竞价：{exc}') from exc
        prev = max((d for d in calendar if d <= weekday), default=None)
        covered = getattr(calendar, 'covered_through', prev)
        if not prev or not covered or covered < weekday:
            raise Skip('无法确认相邻的上一个交易日，已保留原始竞价')
    md, html = paths.REPORTS / f'{prev}.md', paths.REPORTS / f'{prev}.html'
    directory = paths.day_dir(prev)
    marker = directory / 'published.txt'
    if (not all(p.is_file() for p in (md, html, directory/'summary.json', directory/'picks.csv'))
            or (marker.is_file() and marker.read_text(encoding='utf-8') == '待发布')):
        raise Skip(f'上一个交易日 {prev} 的复盘没生成，竞价表无从对照')
    template = html.read_text(encoding='utf-8')
    if template.count(web.AUCTION_SLOT) != 1:
        raise ValueError(f'{prev} 复盘的竞价插入位置缺失或重复，已保留原始竞价和上一版报告')
    picks = _read_csv(directory / 'picks.csv')
    _check_picks(picks, prev, template)
    market = _snapshot_rows(directory, require_date=False)
    rows = picks[picks['list'].isin(report.AUCTION_LISTS)][['list', 'code', 'name', 'amount']]
    rows = rows.rename(columns={'amount': 'prev_amount'})
    price_cols = [c for c in ('close', 'preclose') if c in snap]
    rows = rows.drop(columns='name').merge(snap[['code', 'name', 'pct', 'amount', *price_cols]], on='code', how='inner')
    valid = rows.name.fillna('').map(board.tradable_name).astype(bool)
    excluded_st = rows.loc[rows.name.str.contains('ST',case=False,na=False),'code'].nunique()
    st_by_list = rows[rows.name.str.contains('ST', case=False, na=False)].groupby('list')['code'].nunique()
    rows = rows[valid].copy()
    # 每张名单昨晚几只、今早列出几只：名单和快照是内连接，今早没报价的会悄悄少掉，写出来
    listed = picks[picks['list'].isin(report.AUCTION_LISTS)]
    cover = {k: dict(n=int(g['code'].nunique()), shown=int(rows.loc[rows['list'].eq(k), 'code'].nunique()),
                     st=int(st_by_list.get(k, 0))) for k, g in listed.groupby('list', sort=False)}
    prev_amt = pd.to_numeric(rows.pop('prev_amount'), errors='coerce')
    if market is not None and 'amount' in market:
        market_amt = pd.to_numeric(rows['code'].map(market.set_index('code')['amount']), errors='coerce')
        prev_amt = market_amt.where(market_amt.between(0, float('inf'), inclusive='neither')).fillna(prev_amt)
    # 有竞价成交量却报 0 元成交额是回包不全，金额和占比写「—」，不写成 0
    rows['amount'] = rows['amount'].where(rows['amount'].between(0, float('inf'), inclusive='neither'))
    rows['ratio'] = rows['amount'] / prev_amt.where(
        prev_amt.between(0, float('inf'), inclusive='neither'))
    rows['pct'] = rows['pct'].where(rows['pct'].between(-float('inf'), float('inf'), inclusive='neither'))
    rows['label'] = (rows['pct'] / 100).map(track.gap_label)
    # 竞价价正好等于涨停价（按昨收算到分，和上面分档表同一个判断）；+9.96% 也可能是涨停价
    # True / False / 空（缺昨收或价格无效，核不了）；只对有有效涨幅的行标，和分档表一致
    rows['at_limit'] = report.at_limit_or_unknown(rows).where(rows['pct'].notna())
    # 竞价价留在内存里：网页要给 9:26 的预案标记读 data-p；落盘列不变，旧存档和测试都照旧
    target = paths.day_dir(day) / 'auction_picks.csv'
    flags = _saved_auction_limits(target, rows) if recover and 'preclose' not in snap else None
    if flags is not None:
        rows['at_limit'] = rows.code.map(flags)
        snap = snap.assign(_saved_limit=snap.code.map(flags))
    _write_csv(rows.drop(columns=price_cols), target)
    # Markdown 每张只列前 15 只；网页同序折叠，保留完整明细。
    rows.attrs['excluded_st'] = excluded_st
    shown = rows.groupby('list', sort=False).head(report.SHOW)
    previous = json.loads((paths.day_dir(prev) / 'summary.json').read_text(encoding='utf-8'))
    hints = frozen.passed_hints(frozen.load(), previous.get('mood'), set(shown['list']))
    tiers = report.auction_tiers(picks, snap)
    section = report.auction_section(str(day), shown, hints, total=len(rows), tiers=tiers, cover=cover)
    # 旧日期版网页没有补充段的空位时，MD 也不插，两种格式内容保持一样
    extra_md, extra_html = _read_extra(prev) if template.count(relay.SLOT) == 1 else ('', '')
    base = relay.insert_md(md.read_text(encoding='utf-8'), extra_md)
    title, rest = base.split('\n', 1)
    auction_html = web.auction_section(str(day), rows, hints, tiers=tiers, cover=cover)
    page = relay.insert_html(template, extra_html).replace(web.AUCTION_SLOT, auction_html, 1)
    _latest('\n'.join([title, '', *section, rest.lstrip('\n')]), page)
    log(f'竞价 {day}：对照 {prev} 名单 {len(rows)} 只（{src}）')


def backfill(n: int = 15, force: bool = False) -> list[date]:
    """用涨停池历史（约一个月）和本地日线，把最近 n 个交易日的复盘补出来。"""
    today = date.today()
    days = sources.trade_days(today - timedelta(days=n * 2 + 20), today)
    if days and days[-1] == today and datetime.now().time() < time(15, 0):
        days = days[:-1]
    days = days[-n:]
    if not days:
        raise ValueError('交易日历没有返回可补的已收盘交易日')
    if len(load_info()) < MIN_SNAPSHOT:  # 第一次用：先取一次快照，拿到全部名称和行业
        _update_info(take_snapshot(with_flow=False)[0])
    b = ensure_bars(days[-1])
    f = _features(b)
    done = []
    for d in days:
        if (paths.day_dir(d) / 'summary.json').exists() and not force:
            continue
        if str(d) not in set(f['date']):
            log(f'{d} 本地没有日线，跳过')
            continue
        snap = _saved_snapshot(paths.day_dir(d))[0]
        mid = _saved_snapshot(paths.day_dir(d), midday=True)[0]
        r = process_day(d, f, snap, mid,calendar=b.attrs.get('calendar',days))
        done.append(d)
        log(f"补 {d}：情绪{r['summary']['mood']}，涨停{r['summary']['zt']}")
    last = days[-1]
    summary = paths.day_dir(last) / 'summary.json'
    if summary.exists():
        if last not in done:
            d = paths.day_dir(last)
            if (d / 'rebuild_snapshot.pending').is_file():
                raise Skip('新快照尚未重算名单，暂缓用旧名单重出')
            pools = {k: _cached_pool(d, k) for k in ('zt', 'zb', 'dt', 'yzt')}
            previous = json.loads(summary.read_text(encoding='utf-8'))
            if ZT_REBUILT in (previous.get('source') or ''):
                pools['note'] = ZT_REBUILT
            prev = previous.get('previous_day') or f.loc[f.date < str(last), 'date'].max()
            prior = _cached_pool(paths.day_dir(prev), 'zt') if pd.notna(prev) else None
            snap = _saved_snapshot(d)[0]
            r = recap.build(str(last), f, pools, snap, _saved_snapshot(d, midday=True)[0], load_info(), **_flow_sources(d, snap),
                            previous=prev if pd.notna(prev) else None, prior_zt=prior)
            r['summary'] = {**previous, **{k: v for k, v in r['summary'].items()
                                          if k.startswith(('y_', 'fate'))}}
            r['summary']['mood'] = recap.mood(r['summary'])
            r['lists'] = _lists(last)  # 复用已存名单；仅为旧存档补出当时还没有的去向数据
            themes.annotate(last, r['lists'])
            spec = frozen.load()
            for key, part in r['lists'].items():
                if 'trigger_cut' not in part:
                    # 旧存档的 trigger_price 是穿价，重建展示列时重新计算两个价格。
                    _trigger_columns(key, part, previous, spec)
        publish(last, r, f, b)
    return done


def _lists(day: date) -> dict:
    p = _read_csv(paths.day_dir(day) / 'picks.csv')
    out = {}
    for key in ('ladder', 'first', 'pullback', 'breakout'):
        part = p[p['list'] == key].drop(columns='list') if p is not None else pd.DataFrame(columns=recap.LIST_COLS)
        out[key] = part.reset_index(drop=True)
    return out
