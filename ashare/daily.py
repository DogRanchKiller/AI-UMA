"""四个日常命令：close（盘后复盘）、midday（午间资金）、auction（早盘竞价）、backfill（补历史）。

全部可重跑：同一天再跑一次会覆盖当天的结果，不会重复记账。
是不是交易日由行情自己的日期判断（快照里的交易日、涨停池返回的日期），不靠节假日表。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from time import monotonic
from contextvars import ContextVar
from datetime import date, datetime, time, timedelta

import pandas as pd

from . import (advice, bars, board, frozen, live, online, paths, patterns, recap, regime, relay, report, rules, run_status,
               sources, themes, track, trend, user_picks, web)
from .run_status import status
from .net import repair_deadline

INFO = paths.DATA / 'info.csv'      # 代码 → 名称、行业，取自最近的快照
RULES = paths.DATA / rules.RULES_CSV
CHECKUP_TOTAL = paths.DATA / 'checkup_total.csv'
MIN_SNAPSHOT = 1000                 # 东财快照少于这么多只，当作没取全，改用腾讯
pending_refresh = ContextVar('pending_refresh', default=None)  # CLI 完成本地工作并记状态后才打包


class Skip(Exception):
    """不是该运行的时候（非交易日、时间不对）。退出码 0。"""


def log(msg: str) -> None:
    line = f'[{datetime.now():%m-%d %H:%M:%S}] {msg}'
    print(line, flush=True)
    paths.LOG.parent.mkdir(parents=True, exist_ok=True)
    with open(paths.LOG, 'a', encoding='utf-8') as fh:
        fh.write(line + '\n')


def _write_csv(df: pd.DataFrame, path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    df.to_csv(tmp, index=False, encoding='utf-8-sig')
    os.replace(tmp, path)


def _write_text(text: str, path) -> None:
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
    net = snap.code.map(prices.loc[matched].set_index('code').net_main)
    if not net.notna().any():
        raise ValueError('重叠股票都没有资金净额')
    return snap.assign(net_main=net)


def take_snapshot(today: date | None = None, with_flow: bool = True, qq_window=None) -> tuple[pd.DataFrame, str]:
    """东财快照，备用腾讯行情；需要资金时核对新浪价格再补个股净额。
    qq_window：只收报价时刻在这个时分秒区间里的腾讯行（竞价用，见 sources._qq）。"""
    today = today or date.today()
    cutoff = today.isoformat()

    def latest_rows(frame: pd.DataFrame) -> pd.DataFrame:
        if frame.empty:
            return frame
        dates = frame.trade_date.astype(str)
        valid = dates <= cutoff
        return frame[valid & dates.eq(dates[valid].max())].drop_duplicates('code')

    info = load_info()
    typical = len(info)
    if not typical:
        counts = bars.load().groupby('date').size().tail(5)
        typical = int(counts.median()) if len(counts) else MIN_SNAPSHOT
    choices = []
    try:
        snap = latest_rows(sources.snapshot())
        if not snap.empty:
            choices.append((snap,'东财'))
        if len(snap) >= .95 * typical and (_data_day(snap) == today or today.weekday() >= 5):
            return snap, '东财'
        log(f'东财快照日期或覆盖不足（{len(snap)} 只），核对腾讯')
    except Exception as exc:
        log(f'东财快照失败（{type(exc).__name__}），改用腾讯')
    codes = info['code'].tolist() or sorted(bars.load()['code'].unique())
    try:
        qq = latest_rows(sources.snapshot_qq(codes, qq_window) if qq_window else sources.snapshot_qq(codes))
        if len(qq):
            choices.append((qq, sources.QQ_SOURCE))
    except Exception:
        if not choices:
            raise
    if not choices:
        raise ValueError('没有带行情日期的快照')
    snap, src = max(choices, key=lambda pair: (_data_day(pair[0]), len(pair[0])))
    if len(snap) < typical / 2:
        if not (qq_window and len(snap)):
            raise ValueError(f'{src}快照只有 {len(snap)} 只，平时约 {typical} 只')
        # 竞价只对照昨晚名单，每张名单写明今早列出几只；全市场少了不挡竞价表（盘后照旧要够数）
        log(f'竞价快照只有 {len(snap)} 只（{src}，平时约 {typical} 只），按昨晚名单的覆盖出表')
    if src == sources.QQ_SOURCE and with_flow:
        try:
            checked = _with_sina_flow(snap, sources.sina_flow())
            log(f'新浪个股净额时段已核实且有数：{checked.net_main.count()}/{len(checked)} 只')
            return checked, sources.SINA_SOURCE
        except Exception as exc:
            log(f'新浪资金未采用（{type(exc).__name__}：{exc}）')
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
    quotes = _read_csv(paths.day_dir(day) / 'market.csv')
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
            p = directory/f'{name}.csv'
            if p.is_file() and p.stat().st_size > 6:
                for code in pd.read_csv(p,usecols=['code']).code:
                    traded.setdefault(code,set()).add(str(day))
    return traded


def ensure_bars(through: date, log=log, *, deadline=None, repair_short=False) -> pd.DataFrame:
    """本地日线补到 through（含）为止缺的交易日。"""
    b = bars.load()
    if b.empty:
        start = (through - timedelta(days=220)).isoformat()
        log(f'本地日线为空，从 {paths.SEED} 起步（{start} 起）')
        b = bars.seed(start)
    deadline = deadline if deadline is not None else monotonic()+900
    days = sources.trade_days(date.fromisoformat(b['date'].max()) - timedelta(days=40), through)
    days = sorted(set(days) | {date.fromisoformat(p.parent.name) for p in paths.DAILY.glob('????-??-??/summary.json')
                              if str(through-timedelta(days=40)) <= p.parent.name <= str(through)})
    evidence = _trade_evidence(days)
    progress = paths.DATA/'bar_repair.json'
    pending = json.loads(progress.read_text(encoding='utf-8')) if progress.is_file() else {}
    known = set(zip(b.code,b.date))
    restore = []
    for day in days:
        snap = _read_csv(paths.day_dir(day)/'market.csv')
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
    miss = bars.missing_days(b, days, b['date'].min())
    for day in sorted(set(miss) | {date.fromisoformat(d) for d in pending if d <= str(through)}):
        if monotonic() >= deadline:
            break
        known = set(b.loc[b.date==str(day),'code']); completed = set(pending.get(str(day),[]))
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
    if repair_short and monotonic()<deadline:
        extra=bars.short_history(b,load_info(),date.fromisoformat(b.date.min()),deadline,log)
        if len(extra):
            b=bars.upsert(b,extra,calendar=days,traded=evidence)
            bars.save(b)
    b.attrs.update(calendar=days,traded=evidence)
    return b


def _features(b: pd.DataFrame) -> pd.DataFrame:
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
    try:
        df = _read_csv(directory / f'{kind}.csv')
        if df is not None and df.empty and not (directory/f'{kind}.empty').exists():
            return None  # 旧空文件没有成功凭据，留到晚间补取
        return df
    except pd.errors.EmptyDataError:  # 早期空池落盘时可能连表头也没有
        return None


def industry_days(day, n=5) -> dict:
    day = str(day)
    if n < 1:
        return {'days': [], 'rows': []}
    prior = sorted(p.name for p in paths.DAILY.glob('????-??-??') if p.name < day and
                   any((p / name).is_file() for name in ('summary.json', 'zt.csv', 'picks.csv')))
    days = (prior + [day])[-min(n, 5):]
    meta = load_info().set_index('code')
    directory = paths.day_dir(day)
    picks = _industry_frame(_read_csv(directory / 'picks.csv'), meta)
    counts = []
    for d in days:
        pool = _cached_pool(paths.day_dir(d), 'zt')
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
        market = _industry_frame(_read_csv(directory / 'market.csv'), meta)
        if 'net_main' in market:
            net = market.groupby('industry')['net_main'].agg(lambda g: g.sum(min_count=len(g)))
    selected = picks.drop_duplicates('code')['industry'].value_counts()
    rows = [{'industry': ind, 'zt': moves.loc[ind].tolist(), 'first': None if ind in unknown else int(first.get(ind, 0)),
             'ladder': None if ind in unknown else int(ladder.get(ind, 0)),
             'zb': int(broken.get(ind, 0)) if broken_pool is not None else None,
             'top': None if ind in unknown else int(top.get(ind, 0)),
             'net': recap._yi(net.get(ind)), 'picks': int(selected.get(ind, 0))} for ind in ranking.index[:12]]
    return {'days': days, 'rows': rows}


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
    args = (r['summary'], recent, r['lists'], track.review_summary(t, f, load_info()), datetime.now())
    kw = dict(history=_read_csv(CHECKUP_TOTAL), ind5=industry_days(day), fate=r['fate'],
              theme5=theme_days(day, b=b if b is not None else f))
    text = report.daily(*args, **kw)
    codes = {code for frame in r['lists'].values() for code in frame['code']}
    codes.update(r['fate']['code'])
    if b is None:
        b = bars.load()
    cards = trend.cards(b, codes, day) if codes else {}
    zt = _read_csv(paths.day_dir(day) / 'zt.csv')
    seals = dict(zip(zt['code'], zt['last_seal'])) if zt is not None and 'last_seal' in zt else {}
    page = web.page(*args, **kw, cards=cards, seals=seals,
                    advice=_advice(day, r['lists'], feat, picks, calendar, b, cards))
    _write_text(text, paths.REPORTS / f'{day}.md')
    _write_text(page, paths.REPORTS / f'{day}.html')
    write_doc_pages(args[-1])
    extra_md, extra_html = _write_extra(day, calendar, traded)
    latest = not any(p.parent.name > str(day) for p in paths.DAILY.glob('????-??-??/summary.json'))
    if latest:
        _latest(relay.insert_md(text, extra_md), relay.insert_html(page, extra_html))
    _write_text('等盘中页' if latest else '已发布', marker)
    if latest:
        _request_refresh()
    return text


def _advice(day, lists, f, picks, calendar, b, cards):
    """复盘页「分析所选」的数（advice.py）；出错只记日志，复盘照发，只是没有这个面板。"""
    try:
        d = paths.day_dir(day)
        snap = _read_csv(d / 'market.csv')
        flow = {'东财': '东财', sources.SINA_SOURCE: '新浪'}.get(_flow_sources(d, snap)['close_source'], '')
        net = snap.set_index('code')['net_main'] if flow and snap is not None and 'net_main' in snap else None
        return advice.build(day, f, lists, picks, calendar, b, cards, net, flow)
    except Exception as exc:
        log(f'「分析所选」的数没算出来（{type(exc).__name__}：{exc}），复盘照发')
        return None


def write_doc_pages(generated=None) -> None:
    generated = generated or datetime.now()
    for kind in ('体检', '规则'):
        md = paths.REPORTS / f'{kind}.md'
        if md.is_file():
            _write_text(web.doc_page(kind, md.read_text(encoding='utf-8'), generated), md.with_suffix('.html'))
            _copy_out(f'{kind}.html')


def write_history_page(packing=False) -> None:
    rows, state = history_rows(), status()
    if packing and 'online' in state:
        state['online']['note'] = '截至打包前'
    themes_ok = themes.have(date.fromisoformat(rows[-1]['day'])) if rows else None
    now = datetime.now()
    extra = []
    # 漏档格子和「我的挑选」算不出来时只少这两块，整页照样更新
    for name, build in (('漏档格子', lambda: run_status.day_slots(now)), ('我的挑选', user_picks.review)):
        try:
            extra.append(build())
        except Exception as exc:
            log(f'历史页的{name}没算出来：{type(exc).__name__}: {exc}')
            extra.append(None)
    _write_text(web.history_page(rows, state, now, themes_ok, *extra), paths.REPORTS / '历史.html')
    _copy_out(*(f"{r['day']}.html" for r in rows if r['page']), '历史.html')


def _write_extra(day: date, calendar=(), traded=None) -> tuple[str, str]:
    """晚间补充段（接力）：只进最新版，存一份给 9:26 从日期版重出最新版时插回去。
    这段算不出来或存不下都不影响复盘本身发布：记日志，两份一起留空（最新版就和日期版一样）。"""
    d = paths.day_dir(day)
    try:
        rel = relay.build(str(day), calendar, traded)
        extra = report.relay_section(rel), web.relay_section(rel)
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
    if target:
        try:
            target.mkdir(parents=True, exist_ok=True)
            for name in names:
                shutil.copyfile(paths.REPORTS / name, target / name)
        except OSError as exc:
            log(f'复制到 {target} 失败：{exc}')


def _request_refresh():
    if pending_refresh.get() is None:
        refresh_live()
    else:
        pending_refresh.set(True)


def _pages():
    pages = {}
    for kind, name in (('复盘', '最新'), ('历史', '历史'), ('体检', '体检'), ('规则', '规则'), ('模拟', '模拟')):
        path = paths.REPORTS / f'{name}.html'
        if path.is_file():
            pages[kind] = path.read_text(encoding='utf-8')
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


def refresh_live() -> bool:
    """本地状态已就绪，再打包栏目；线上推送结果只能留待下一包展示。"""
    try:
        write_history_page(packing=True)
    except Exception as exc:
        log(f'刷新历史页失败：{exc}')
    if paths.SITE_KEY.is_file():
        (paths.DATA/'online_repack.pending').touch()
    try:
        batch = _live_batch()
        pages = _pages()
        data = live_data(pages)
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
        if batch != _live_batch() or data['day'] != batch[0]:
            raise Skip('打包期间复盘已更新，暂缓打包')
    except Skip as exc:
        log(str(exc))
        return False
    _write_text(live.page(data), paths.REPORTS / '盘中.html')
    _copy_out('盘中.html')
    marker = paths.DAILY/batch[0]/'published.txt'
    if batch[0] and marker.is_file() and marker.read_text(encoding='utf-8') == '等盘中页':
        _write_text('已发布',marker)
    return online.publish(data, log, pages=pages)


LIVE_SUMMARY = ('day', 'mood', 'zt', 'zb', 'dt', 'zb_rate', 'y_zt_avg')   # 盘中页拿来和收盘比的几项
NOTE_SLOTS = {'noon': '午休', 'close': '收盘后'}


def _plain(v):
    # JSON 写不了 NaN（浏览器的 JSON.parse 会报错），换成 null
    return None if isinstance(v, float) and v != v else v


def live_data(pages=None) -> dict:
    """盘中页的数据（见 live.page）：最近一次复盘的名单、最近两次复盘的情绪、agent 的点评。"""
    done = sorted(p.parent.name for p in paths.DAILY.glob('????-??-??/summary.json'))[-2:]
    days = [json.loads((paths.DAILY / d / 'summary.json').read_text(encoding='utf-8')) for d in done]
    day = done[-1] if done else ''
    f = paths.DAILY / day / 'picks.csv'
    picks = _read_csv(f) if day else None
    lists = [] if picks is None else [
        {'code': r.code, 'name': r.name, 'list': r.list, 'boards': int(r.boards) if r.boards == r.boards else 0,
         'close': _plain(round(float(r.close), 2)),
         'amount': _plain(float(getattr(r, 'amount', 'nan'))),     # 成交额（元），盘中页 9:25 算竞价成交占比
         **{k: _plain(getattr(r,k,None)) or '' for k in ('reason','top_concept')}} for r in picks.itertuples()]
    pages = _pages() if pages is None else pages
    spec = frozen.load()
    summary = days[-1] if days else {}
    for item in lists:
        extra = frozen.trigger(spec, item['list'], summary.get('mood'), item['close'],
                               'top' if item['list']=='ladder' and item['boards']==summary.get('top_boards') else 0)
        if extra:
            item['trigger'] = extra
    payload = json.dumps(pages, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    version = hashlib.sha256(payload).hexdigest()[:16] if pages else ''
    return {'day': day, 'pages_v': version, 'made': f'{datetime.fromtimestamp(f.stat().st_mtime):%m-%d %H:%M}' if picks is not None else '',
            'lists': lists, 'days': [{k: _plain(s.get(k)) for k in LIVE_SUMMARY} for s in days], 'notes': _notes()}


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
        item['seen'] = {k: _plain(s.get(k)) for k in LIVE_SUMMARY if k != 'day'}
    items.append(item)
    items.sort(key=lambda it: it['at'], reverse=True)    # 新的在上面
    _write_text(json.dumps({'day': day, 'items': items}, ensure_ascii=False, indent=1), paths.NOTES)
    log(f'点评（{NOTE_SLOTS[slot]}）已写入，{len(text)} 字')
    _request_refresh()


SOURCE_RANK = {'': 0, sources.QQ_SOURCE: 1, sources.SINA_SOURCE: 2, '东财': 3}
SOURCE_PENDING = '资金来源待确认'


def _write_snapshot(frame, csv_path, source_path, source):
    # 两个文件不能一次替换。跨口径时先标待确认，中途被打断也不会拿异源资金相减。
    previous = source_path.read_text(encoding='utf-8').strip() if source_path.is_file() else ''
    if previous != source and (sources.SINA_SOURCE in previous or sources.SINA_SOURCE in source):
        _write_text(SOURCE_PENDING, source_path)
    _write_csv(frame, csv_path)
    _write_text(source, source_path)


def _saved_source(directory, snap):
    path = directory / 'source.txt'
    if path.is_file():
        label = path.read_text(encoding='utf-8').strip()
        if label:
            return label
    return '东财' if snap is not None and 'net_main' in snap and snap.net_main.notna().any() else sources.QQ_SOURCE


def _source_kind(label):
    # source.txt 可能另带「（腾讯补 N 只……）」的覆盖说明。
    return next((src for src in SOURCE_RANK if src and label.startswith(src)), '')


def _flow_sources(directory, snap):
    close_source = _source_kind(_saved_source(directory, snap))
    path = directory / 'midday_source.txt'
    # 加入新浪备用前，只有东财会写 midday.csv。
    midday_source = path.read_text(encoding='utf-8').strip() if path.is_file() else '东财'
    return dict(close_source=close_source, midday_source=midday_source)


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
        r = process_day(d, f, _read_csv(paths.day_dir(d) / 'market.csv'), _read_csv(paths.day_dir(d) / 'midday.csv'),pools,calendar=calendar)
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
    if day != now.date() or now.hour < 18:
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
    now = now or datetime.now()
    today = paths.day_dir(now.date())
    saved = _read_csv(today/'market.csv')
    finished = (today/'summary.json').is_file()
    previous = json.loads((today/'summary.json').read_text(encoding='utf-8')) if finished and not force else {}
    marker = today/'published.txt'
    interrupted = finished and (not marker.is_file() or marker.read_text(encoding='utf-8') != '已发布')
    late_theme = finished and _record_themes(now.date())
    typical = len(load_info()) or MIN_SNAPSHOT
    saved_label = _saved_source(today, saved)
    complete = (_source_kind(saved_label) == '东财' and saved is not None and len(saved) >= .95*typical
                and saved.net_main.count() >= .95*len(saved))
    local_only = saved is not None and saved_label != SOURCE_PENDING and (interrupted or late_theme or (not force and complete))
    if local_only:
        snap, src = saved, _source_kind(saved_label)
    else:
        try:
            snap, src = take_snapshot(now.date())
        except (OSError, ValueError, RuntimeError) as exc:
            if not (finished and now.hour >= 18 and _source_kind(saved_label) and saved is not None
                    and len(saved) >= typical / 2 and 'trade_date' in saved
                    and saved.trade_date.astype(str).eq(str(now.date())).all()):
                raise
            log(f'{now.date()} 升级快照失败（{exc}），用当天已存的{saved_label}快照继续补档')
            snap, src = saved, _source_kind(saved_label)
    day = _data_day(snap)
    if day == now.date() and now.time() < time(15, 0) and not force:
        _catch_up(day)
        raise Skip('还没收盘，15:00 之后再跑')
    d = paths.day_dir(day)
    saved = _read_csv(d/'market.csv') if day != now.date() else saved
    use_saved, label = False, None
    if saved is not None:
        if day != now.date():
            saved_label = _saved_source(d, saved)
        saved_src = _source_kind(saved_label)
        extra = snap[~snap['code'].isin(saved['code'])]
        if SOURCE_RANK[src] < SOURCE_RANK[saved_src] and _data_day(saved) == day and len(extra):
            # 备用源多给了已存快照里没有的票：补进去（这些票没有资金和行业），已存的资金不丢
            log(f'{src}多给了 {len(extra)} 只，补进已存的{saved_src}快照')
            label = f'{saved_src}（腾讯补 {len(extra)} 只，这些没有资金和行业）'
            extra = extra.assign(net_main=float('nan'))  # 东财快照不能混入新浪资金
            snap, src = pd.concat([saved, extra.reindex(columns=saved.columns)], ignore_index=True), saved_src
        new_quality = (len(snap),snap.net_main.count())
        saved_quality = (len(saved),saved.net_main.count())
        use_saved = (SOURCE_RANK[src] < SOURCE_RANK[saved_src] or
                     (src == saved_src and new_quality <= saved_quality) or
                     (len(snap) < .95 * len(saved)))
        if use_saved:
            snap, src, label = saved, saved_src, saved_label
    day_bars = bars.from_snapshot(snap, day, log=log)
    if day_bars.empty:
        raise ValueError(f'{day} 收盘快照没有可核实的日线，保留原归档')
    # 旧复盘仍标已发布时，更换快照要从更新 info 和日线开始重做。
    rebuild = d / 'rebuild_snapshot.pending'
    if not use_saved:
        if (d/'summary.json').exists():
            _write_text('待重算', rebuild)
        _write_snapshot(snap, d/'market.csv', d/'source.txt', label or src)
    elif not (d/'source.txt').is_file():
        _write_text(label or src, d / 'source.txt')
    if (d/'summary.json').is_file() and day != now.date():
        late_theme = _record_themes(day)
    if (d / 'summary.json').exists() and not force:
        if use_saved and not rebuild.exists():
            reasons = []
            if d != today:
                previous = json.loads((d/'summary.json').read_text(encoding='utf-8'))
            if not _has_pools(day) or previous.get('pool_missing'):
                reasons.append('池子没取全')
            if interrupted or not (paths.REPORTS / f'{day}.html').is_file():
                reasons.append('报告没生成')
            if late_theme:
                reasons.append('当天题材刚补上')
            b = bars.load()
            if day == now.date() and now.hour >= 18 and _evening_cache(now, day, b):
                reasons.append('相似日缓存已更新')
            if previous.get('frozen_error'):
                reasons.append('冻结账没记上')
            repairing = previous.get('missing_bar_days') or (paths.DATA/'bar_repair.json').is_file()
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
            r = process_day(day, f, snap, _read_csv(d/'midday.csv'), pools, calendar=calendar,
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
    calendar = b.attrs['calendar']; evidence = b.attrs['traded']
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
    mid = _read_csv(d / 'midday.csv')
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
    snap, src = take_snapshot(now.date())
    if clock() >= datetime.combine(now.date(),time(13)):
        raise Skip('午间快照 13:00 以后才取完，跳过')
    day = _data_day(snap)
    if day != now.date():
        raise Skip('今天不是交易日')
    if src not in ('东财', sources.SINA_SOURCE):
        raise Skip('东财不可用，午间没有主力资金数据，跳过')
    d = paths.day_dir(day)
    _write_snapshot(snap[['code', 'name', 'pct', 'amount', 'net_main']], d/'midday.csv', d/'midday_source.txt', src)
    net = snap.loc[snap['name'].map(board.tradable_name), 'net_main']
    # 快照只回来一部分时（东财半包、腾讯又失败）不能把这部分的和说成主板合计，门槛和 take_snapshot 一样
    expected = len(load_info())
    full = bool(expected) and len(snap) >= .95 * expected   # 没有资料表就不知道平常多少只，不报合计
    amount = f'{net.sum() / 1e8:+.1f} 亿' if src == '东财' and full and len(net) and net.notna().all() else '—'
    log(f'午间快照 {day}：{len(snap)} 只（{src}），主板主力净额 {amount}')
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
    picks = _read_csv(paths.day_dir(prev) / 'picks.csv')
    market = _read_csv(paths.day_dir(prev) / 'market.csv')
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
    prev_amt = rows.pop('prev_amount')
    if market is not None:
        market_amt = rows['code'].map(market.set_index('code')['amount'])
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
    rows = rows.drop(columns=price_cols)
    _write_csv(rows, paths.day_dir(day) / 'auction_picks.csv')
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
    _request_refresh()
    log(f'竞价 {day}：对照 {prev} 名单 {len(rows)} 只（{src}）')
    return day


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
        snap = _read_csv(paths.day_dir(d) / 'market.csv')
        mid = _read_csv(paths.day_dir(d) / 'midday.csv')
        r = process_day(d, f, snap, mid,calendar=b.attrs.get('calendar',days))
        done.append(d)
        log(f"补 {d}：情绪{r['summary']['mood']}，涨停{r['summary']['zt']}")
    last = days[-1]
    summary = paths.day_dir(last) / 'summary.json'
    if summary.exists():
        if last not in done:
            d = paths.day_dir(last)
            pools = {k: _cached_pool(d, k) for k in ('zt', 'zb', 'dt', 'yzt')}
            previous = json.loads(summary.read_text(encoding='utf-8'))
            if ZT_REBUILT in (previous.get('source') or ''):
                pools['note'] = ZT_REBUILT
            prev = previous.get('previous_day') or f.loc[f.date < str(last), 'date'].max()
            prior = _cached_pool(paths.day_dir(prev), 'zt') if pd.notna(prev) else None
            snap = _read_csv(d / 'market.csv')
            r = recap.build(str(last), f, pools, snap, _read_csv(d / 'midday.csv'), load_info(), **_flow_sources(d, snap),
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
