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
from contextvars import ContextVar
from datetime import date, datetime, time, timedelta

import pandas as pd

from . import bars, board, live, online, paths, patterns, recap, report, rules, sources, track, trend, web
from .run_status import status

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


def _update_info(snap: pd.DataFrame, overwrite: bool = True) -> pd.DataFrame:
    """并入名称和行业。涨停池的行业名被截成 4 个字（「计算机设备」只给「计算机设」），
    所以涨停池用 overwrite=False：只给还没有行业的票补上，不覆盖快照给的全称。"""
    old = load_info()
    new = snap[['code', 'name', 'industry']].drop_duplicates('code', keep='last').copy()
    new['industry'] = new['industry'].fillna('')
    if len(old):
        known = new['code'].map(old.set_index('code')['industry']).fillna('')
        use_old = (known != '') if not overwrite else (new['industry'] == '')
        new['industry'] = new['industry'].where(~use_old, known)
        new = pd.concat([old[~old['code'].isin(new['code'])], new], ignore_index=True)
    _write_csv(new.sort_values('code'), INFO)
    return new


def take_snapshot() -> tuple[pd.DataFrame, str]:
    """东财快照，失败时退回腾讯（没有资金和行业）。返回 (表, 来源)。"""
    try:
        snap = sources.snapshot()
        if len(snap) >= MIN_SNAPSHOT:
            return snap, '东财'
        log(f'东财快照只有 {len(snap)} 只，改用腾讯')
    except Exception as exc:
        log(f'东财快照失败（{type(exc).__name__}），改用腾讯')
    codes = load_info()['code'].tolist() or sorted(bars.load()['code'].unique())
    return sources.snapshot_qq(codes), '腾讯（无主力资金、无行业）'


def _data_day(snap: pd.DataFrame) -> date:
    return snap['trade_date'].mode().iloc[0]


ZT_REBUILT = '东财涨停池这天的名单不完整，按下一个交易日的「昨日涨停」名单重建，没有首封时间、炸板次数和封单'


def _pool(kind: str, day: date) -> tuple[date | None, pd.DataFrame | None]:
    try:
        return sources.pool(kind, day)
    except sources.PoolError as exc:
        log(str(exc))
    except Exception as exc:
        log(f'{kind} 池取数失败（{type(exc).__name__}）')
    return None, None


def _zt_from_next_day(day: date, f: pd.DataFrame) -> pd.DataFrame | None:
    """用下一个交易日的昨日涨停池重建 day 的涨停池；还没有下一个交易日或取不到时返回 None。

    名单和连板数与东财涨停池一致（2026-11-16 到 12-03 的干净回包逐只对过），收盘价、涨幅、成交额取日线。
    昨日涨停池会把 day 当天停牌的票按它最后一个交易日列进来：日线里 day 之前有、当天没有的去掉。
    """
    later = [d for d in sources.trade_days(day + timedelta(days=1), day + timedelta(days=20)) if d > day]
    if not later:
        return None
    got, y = _pool('yzt', later[0])
    if got != later[0]:
        return None
    d = str(day)
    bar = f[f['date'] == d].set_index('code')
    y = y[y['code'].isin(bar.index) | ~y['code'].isin(set(f.loc[f['date'] < d, 'code']))]
    log(f'{day} 涨停池改用 {later[0]} 的昨日涨停池重建：{len(y)} 只')
    return pd.DataFrame({'code': y['code'], 'name': y['name'], 'close': y['code'].map(bar['close']),
                         'pct': y['code'].map(bar['pct']) * 100, 'amount': y['code'].map(bar['amount']),
                         'industry': y['industry'], 'boards': y['y_boards']}).reset_index(drop=True)


def _pools(day: date, f: pd.DataFrame) -> dict:
    """四个池子：取到干净的就存一份，取不到用存下的。涨停池取不到也没存过时，用下一个交易日的昨日涨停池重建。"""
    out = {}
    zt_ok = False
    for kind in ('zt', 'zb', 'dt', 'yzt'):  # zt 必须在最前
        cached = paths.day_dir(day) / f'{kind}.csv'
        got, df = _pool(kind, day)
        if kind == 'zt':
            if got != day and not cached.exists():
                df = _zt_from_next_day(day, f)
                if df is not None:
                    got, out['note'] = day, ZT_REBUILT
            zt_ok = got == day
        elif got is None and df is not None and zt_ok:
            got = day  # 涨停池查得到，这个池子是空的：那天确实没有（比如没有跌停）
        if got == day:
            _write_csv(df, cached)
            out[kind] = df
            if len(df):
                _update_info(df, overwrite=False)
        else:
            out[kind] = _read_csv(cached)
    return out


def ensure_bars(through: date, log=log) -> pd.DataFrame:
    """本地日线补到 through（含）为止缺的交易日。"""
    b = bars.load()
    if b.empty:
        start = (through - timedelta(days=220)).isoformat()
        log(f'本地日线为空，从 {paths.SEED} 起步（{start} 起）')
        b = bars.seed(start)
    days = sources.trade_days(date.fromisoformat(b['date'].max()) - timedelta(days=40), through)
    miss = bars.missing_days(b, days, b['date'].min())
    if miss:
        log(f'补日线：{miss[0]} 到 {miss[-1]}，共 {len(miss)} 天')
        new = bars.fetch_days(sorted(b['code'].unique()), min(miss), max(miss), log)
        new = new[new['date'].astype(str).isin({str(d) for d in miss})]
        b = bars.upsert(b, new)
        bars.save(b)
    gaps = bars.holes(b, days)[:50]
    if gaps:
        log(f'补个股漏掉的日子：{len(gaps)} 处')
        parts = [bars.fetch_days([code], beg, end, log) for code, beg, end in gaps]
        parts = [p for p in parts if len(p)]
        if parts:
            b = bars.upsert(b, pd.concat(parts, ignore_index=True))
            bars.save(b)
    return b


def _features(b: pd.DataFrame) -> pd.DataFrame:
    # 只用最近 120 个交易日，够算形态和名单的事后结果，也快
    keep = bars.dates(b)[-120:]
    return patterns.signals(patterns.features(b[b['date'].isin(keep)]))


def _summaries(upto: str, n: int = 5) -> list[dict]:
    rows = []
    for d in sorted(p.name for p in paths.DAILY.glob('????-??-??') if p.name <= upto)[-n:]:
        f = paths.DAILY / d / 'summary.json'
        if f.exists():
            rows.append(json.loads(f.read_text(encoding='utf-8')))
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
        return _read_csv(directory / f'{kind}.csv')
    except pd.errors.EmptyDataError:  # 早期空池落盘时可能连表头也没有
        return pd.DataFrame(columns=['code', 'name', 'industry', 'boards', 'y_boards', 'pct'])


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
    market = _industry_frame(_read_csv(directory / 'market.csv'), meta)
    net = market.groupby('industry')['net_main'].agg(lambda g: g.sum(min_count=len(g))) if 'net_main' in market else {}
    selected = picks.drop_duplicates('code')['industry'].value_counts()
    rows = [{'industry': ind, 'zt': moves.loc[ind].tolist(), 'first': None if ind in unknown else int(first.get(ind, 0)),
             'ladder': None if ind in unknown else int(ladder.get(ind, 0)),
             'zb': int(broken.get(ind, 0)) if broken_pool is not None else None,
             'top': None if ind in unknown else int(top.get(ind, 0)),
             'net': recap._yi(net.get(ind)), 'picks': int(selected.get(ind, 0))} for ind in ranking.index[:12]]
    return {'days': days, 'rows': rows}


def history_rows() -> list[dict]:
    rows = []
    for path in sorted(paths.DAILY.glob('????-??-??/summary.json')):
        d = path.parent
        s = json.loads(path.read_text(encoding='utf-8'))
        row = {k: s.get(k) for k in ('mood', 'zt', 'zb', 'dt', 'zb_rate', 'y_zt', 'y_zt_avg', 'y_promote',
                                     'top_boards', 'net_main', 'amount')}
        picks = _read_csv(d / 'picks.csv')
        counts = picks['list'].value_counts() if picks is not None else {}
        src = d / 'source.txt'
        source = s.get('source') or ''
        kind = 'bars' if '日线推算' in source else 'rebuilt' if '重建' in source else ''
        rows.append({**row, 'day': d.name, 'source': source, 'source_kind': kind,
                     'snap': src.read_text(encoding='utf-8').strip() if src.is_file() else '',
                     'page': (paths.REPORTS / f'{d.name}.html').is_file(),
                     'lists': {k: int(counts.get(k, 0)) for k in report.LIST_TITLES}})
    return rows


def process_day(day: date, f: pd.DataFrame, snap=None, mid=None, pools=None) -> dict:
    """整理一天并落盘；返回 recap。"""
    pools = pools if pools is not None else _pools(day, f)
    r = recap.build(str(day), f, pools, snap, mid, load_info())
    d = paths.day_dir(day)
    rows = [df.assign(list=k) for k, df in r['lists'].items() if len(df)]
    _write_csv(pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=['list', *recap.LIST_COLS]),
               d / 'picks.csv')
    _write_text(json.dumps(r['summary'], ensure_ascii=False, indent=1, default=str), d / 'summary.json')
    track.record(str(day), r['lists'])
    return r


def publish(day: date, r: dict, f: pd.DataFrame, b=None) -> str:
    picks = track.load_picks()
    if (f['date'] > str(day)).any() or (picks['date'] > str(day)).any():
        b = b if b is not None else bars.load()
        cutoff = _features(b[b['date'] <= str(day)])
        t = track.evaluate(picks[picks['date'] <= str(day)], cutoff)
    else:
        t = track.evaluate(picks, f)
        track.save_track(t)
    args = (r['summary'], _summaries(str(day)), r['lists'], track.summarize(t), datetime.now())
    kw = dict(history=_read_csv(CHECKUP_TOTAL), rule_res=rules.load(RULES), ind5=industry_days(day), fate=r['fate'])
    text = report.daily(*args, **kw)
    codes = {code for frame in r['lists'].values() for code in frame['code']}
    codes.update(r['fate']['code'])
    cards = trend.cards(b if b is not None else bars.load(), codes, day) if codes else {}
    page = web.page(*args, **kw, cards=cards)
    _write_text(text, paths.REPORTS / f'{day}.md')
    _write_text(page, paths.REPORTS / f'{day}.html')
    write_doc_pages(args[-1])
    _latest(text, page)
    return text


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
    _write_text(web.history_page(rows, state, datetime.now()), paths.REPORTS / '历史.html')
    _copy_out(*(f"{r['day']}.html" for r in rows if r['page']), '历史.html')


def _latest(text: str, page: str) -> None:
    for name, body in (('最新.md', text), ('最新.html', page)):
        _write_text(body, paths.REPORTS / name)
    _copy_out('最新.md', '最新.html')
    _request_refresh()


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
    for kind, name in (('复盘', '最新'), ('历史', '历史'), ('体检', '体检'), ('规则', '规则')):
        path = paths.REPORTS / f'{name}.html'
        if path.is_file():
            pages[kind] = path.read_text(encoding='utf-8')
    return pages


def refresh_live() -> bool:
    """本地状态已就绪，再打包栏目；线上推送结果只能留待下一包展示。"""
    try:
        write_history_page(packing=True)
    except Exception as exc:
        log(f'刷新历史页失败：{exc}')
    pages = _pages()
    data = live_data(pages)
    _write_text(live.page(data), paths.REPORTS / '盘中.html')
    _copy_out('盘中.html')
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
         'close': _plain(round(float(r.close), 2))} for r in picks.itertuples()]
    pages = _pages() if pages is None else pages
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
    if days and day not in days:
        raise ValueError(f'{day} 不是交易日，不写点评')
    evidence = ('auction.csv', 'auction_picks.csv', 'midday.csv', 'market.csv', 'summary.json', 'picks.csv')
    if not days and not any((paths.day_dir(day) / name).is_file() for name in evidence):
        raise ValueError(f'{day} 交易日历不可用，且没有当天的竞价、午间或盘后数据，不写点评')
    old, day = _notes(), str(day)
    items = [it for it in old['items'] if old['day'] == day and it['slot'] != NOTE_SLOTS[slot]]
    items.append({'slot': NOTE_SLOTS[slot], 'at': f'{now:%H:%M}', 'text': text})
    items.sort(key=lambda it: it['at'], reverse=True)    # 新的在上面
    _write_text(json.dumps({'day': day, 'items': items}, ensure_ascii=False, indent=1), paths.NOTES)
    log(f'点评（{NOTE_SLOTS[slot]}）已写入，{len(text)} 字')
    _request_refresh()


SOURCE_RANK = {'': 0, '腾讯（无主力资金、无行业）': 1, '东财': 2}


def _has_pools(day: date) -> bool:
    d = paths.day_dir(day)
    return (d / 'zt.csv').is_file() and (d / 'zb.csv').is_file()


def _catch_up(before: date, pools_too: bool = False) -> date | None:
    """before 之前两周内没整理过的交易日（那几天电脑没开），用涨停池历史和本地日线补上。

    pools_too：当时没取到涨停池或炸板池的日子也重做一遍。涨停池重取还不完整时，
    按下一个交易日的昨日涨停池重建（见 _pools）。返回日历里的上一个交易日，供竞价对照。
    """
    calendar = sources.trade_days(before - timedelta(days=14), before - timedelta(days=1))
    days = [d for d in calendar if not (paths.day_dir(d) / 'summary.json').exists() or (pools_too and not _has_pools(d))]
    if days:
        _reprocess(days)
    return max(calendar, default=None)


def _reprocess(days: list[date]) -> list[date]:
    """用存下的快照、午间数据和本地日线把这些天整理一遍（池子重取），发布最后一天。

    这次已经有一天没取全涨停池、炸板池时，后面整理过、只缺池子的日子留到下次：接口多半还没好，
    请求超时的话每天要好几分钟，会拖住当天的复盘。没整理过的日子照样整理。
    """
    b = ensure_bars(days[-1])
    f = _features(b)
    done, stuck, later = [], False, 0
    for d in days:
        again = (paths.day_dir(d) / 'summary.json').exists()
        if again and stuck:
            later += 1
            continue
        if str(d) not in set(f['date']):
            log(f'{d} 本地没有日线，补不了')
            continue
        r = process_day(d, f, _read_csv(paths.day_dir(d) / 'market.csv'), _read_csv(paths.day_dir(d) / 'midday.csv'))
        done.append((d, r))
        miss = ''
        if not (paths.day_dir(d) / 'zt.csv').is_file():
            miss = '，涨停池没取到，按日线推算'
        elif not (paths.day_dir(d) / 'zb.csv').is_file():
            miss = '，炸板池没取到，情绪不明'
        stuck = stuck or bool(miss)
        log(f"{'重做' if again else '补上没整理的'} {d}：情绪{r['summary']['mood']}，涨停{r['summary']['zt']}{miss}")
    if later:
        log(f'涨停池或炸板池仍有缺失，另外 {later} 天缺池子的日子下次盘后再重做')
    if done:
        publish(done[-1][0], done[-1][1], f, b)
    return [d for d, _ in done]


def close(force: bool = False, now: datetime | None = None) -> date:
    now = now or datetime.now()
    snap, src = take_snapshot()
    day = _data_day(snap)
    if day == now.date() and now.time() < time(15, 0) and not force:
        _catch_up(day)
        raise Skip('还没收盘，15:00 之后再跑')
    d = paths.day_dir(day)
    if (d / 'summary.json').exists() and not force:
        before = (d / 'source.txt').read_text(encoding='utf-8').strip() if (d / 'source.txt').exists() else ''
        if SOURCE_RANK.get(src, 0) <= SOURCE_RANK.get(before, 0):
            reasons = []
            if not _has_pools(day):
                reasons.append('涨停池或炸板池没取全')
            if not (paths.REPORTS / f'{day}.html').is_file():
                reasons.append('报告没生成')
            if not reasons:
                raise Skip(f'{day} 已经整理过')
            log(f"{day} {'，'.join(reasons)}，用存下的快照重做")
            _reprocess([day])
            return day
    _catch_up(day, pools_too=True)
    log(f'收盘复盘 {day}，快照 {len(snap)} 只（{src}）')
    _write_csv(snap, d / 'market.csv')
    _write_text(src, d / 'source.txt')
    _update_info(snap)
    b = ensure_bars(day - timedelta(days=1))
    b = bars.upsert(b, bars.from_snapshot(snap, day))
    bars.save(b)
    f = _features(b)
    mid = _read_csv(d / 'midday.csv')
    r = process_day(day, f, snap, mid)
    publish(day, r, f, b)
    s = r['summary']
    log(f"完成：情绪{s['mood']}，涨停{s['zt']}，首板{len(r['lists']['first'])}，"
        f"回调{len(r['lists']['pullback'])}，突破{len(r['lists']['breakout'])}")
    return day


def midday(now: datetime | None = None) -> date:
    now = now or datetime.now()
    if not time(11, 30) <= now.time() < time(13, 0):
        raise Skip('午间快照只在 11:30–13:00 之间取')
    snap, src = take_snapshot()
    day = _data_day(snap)
    if day != now.date():
        raise Skip('今天不是交易日')
    if src != '东财':
        raise Skip('东财不可用，午间没有主力资金数据，跳过')
    _write_csv(snap[['code', 'name', 'pct', 'amount', 'net_main']], paths.day_dir(day) / 'midday.csv')
    net = snap.loc[snap['name'].map(board.tradable_name), 'net_main']
    amount = f'{net.sum() / 1e8:+.1f} 亿' if len(net) and net.notna().all() else '—'
    log(f'午间快照 {day}：{len(snap)} 只，主板主力净额 {amount}')
    return day


def gap_hints(rows: pd.DataFrame) -> dict:
    """规则实验里「按次日开盘分组」站得住的做法，只列今早名单里出现的开盘情况；成交有保证的优先。"""
    res = rules.load(RULES)
    if res is None:
        return {}
    out = {}
    for key, part in rows.groupby('list', sort=False):
        for label in [g for g in track.GAP_ORDER if g in set(part['label'])]:
            good = rules.best(res, key, 'gap', label, 1)
            if good.empty:
                good = rules.best(res, key, 'gap', label, 1, sure=False)
            text = rules.describe(good.iloc[0]) if len(good) else '历史上没有站得住的做法'
            out.setdefault(key, []).append(f'{label}：{text}')
    return out


def auction(now: datetime | None = None, *, clock=datetime.now) -> date:
    now = now or clock()
    if not time(9, 25) <= now.time() < time(9, 30):
        raise Skip('竞价结果只在 9:25–9:30 之间取')
    snap, src = take_snapshot()
    if clock() >= datetime.combine(now.date(), time(9, 30)):
        raise Skip('竞价数据 9:30 以后才取完，可能混进开盘后的成交，今天不出竞价表')
    day = _data_day(snap)
    if day != now.date():
        raise Skip('今天不是交易日')
    _write_csv(snap[['code', 'name', 'pct', 'close', 'amount']], paths.day_dir(day) / 'auction.csv')
    prev = _catch_up(day)  # 先补漏报，但只对照日历里的上一个交易日
    if not prev:
        raise Skip('交易日历没有上一个交易日，竞价表无从对照')
    md, html = paths.REPORTS / f'{prev}.md', paths.REPORTS / f'{prev}.html'
    if not md.is_file() or not html.is_file():
        raise Skip(f'上一个交易日 {prev} 的复盘没生成，竞价表无从对照')
    picks = _read_csv(paths.day_dir(prev) / 'picks.csv')
    market = _read_csv(paths.day_dir(prev) / 'market.csv')
    rows = picks[picks['list'].isin(['ladder', 'first', 'pullback', 'breakout'])][['list', 'code', 'name', 'amount']]
    rows = rows.rename(columns={'amount': 'prev_amount'})
    rows = rows.merge(snap[['code', 'pct', 'amount']], on='code', how='inner')
    prev_amt = rows.pop('prev_amount')
    if market is not None:
        prev_amt = rows['code'].map(market.set_index('code')['amount']).fillna(prev_amt)
    rows['ratio'] = rows['amount'] / prev_amt
    rows['label'] = (rows['pct'] / 100).map(track.gap_label)
    _write_csv(rows, paths.day_dir(day) / 'auction_picks.csv')
    # 9:26 到开盘只有几分钟：每张名单只列前 15 只，顺序和昨晚报告一样
    shown = rows.groupby('list', sort=False).head(report.SHOW)
    hints = gap_hints(shown)
    section = report.auction_section(str(day), shown, hints, total=len(rows))
    base = md.read_text(encoding='utf-8')
    title, rest = base.split('\n', 1)
    page = html.read_text(encoding='utf-8').replace(
        web.AUCTION_SLOT, web.auction_section(str(day), shown, hints, total=len(rows)), 1)
    _latest('\n'.join([title, '', *section, rest.lstrip('\n')]), page)
    log(f'竞价 {day}：对照 {prev} 名单 {len(rows)} 只（{src}）')
    return day


def backfill(n: int = 15, force: bool = False) -> list[date]:
    """用涨停池历史（约一个月）和本地日线，把最近 n 个交易日的复盘补出来。"""
    today = date.today()
    days = sources.trade_days(today - timedelta(days=n * 2 + 20), today)
    if days and days[-1] == today and datetime.now().time() < time(15, 0):
        days = days[:-1]
    days = days[-n:]
    if len(load_info()) < MIN_SNAPSHOT:  # 第一次用：先取一次快照，拿到全部名称和行业
        _update_info(take_snapshot()[0])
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
        r = process_day(d, f, snap, mid)
        done.append(d)
        log(f"补 {d}：情绪{r['summary']['mood']}，涨停{r['summary']['zt']}")
    last = days[-1]
    summary = paths.day_dir(last) / 'summary.json'
    if summary.exists():
        if last not in done:
            d = paths.day_dir(last)
            pools = {k: _cached_pool(d, k) for k in ('zt', 'zb', 'dt', 'yzt')}
            previous = json.loads(summary.read_text(encoding='utf-8'))
            if previous.get('source') == ZT_REBUILT:
                pools['note'] = ZT_REBUILT
            r = recap.build(str(last), f, pools, _read_csv(d / 'market.csv'), _read_csv(d / 'midday.csv'), load_info())
            r['lists'] = _lists(last)  # 复用已存名单；仅为旧存档补出当时还没有的去向数据
        publish(last, r, f, b)
    return done


def _lists(day: date) -> dict:
    p = _read_csv(paths.day_dir(day) / 'picks.csv')
    out = {}
    for key in ('ladder', 'first', 'pullback', 'breakout'):
        part = p[p['list'] == key].drop(columns='list') if p is not None else pd.DataFrame(columns=recap.LIST_COLS)
        out[key] = part.reset_index(drop=True)
    return out
