"""每天记下涨停股的涨停原因和当天最强的概念板块（同花顺涨停池），给以后检验题材用。

为什么自己记：概念板块的历史成分取不到，现成的「现在的成分」套到历史上会偏好（很多概念是题材火了才建的）。
这里每天收盘存当天的原话，以后才能用「当时就知道的题材」做检验。

来源 data.10jqka.com.cn/dataapi/limit_up/：limit_up_pool（涨停股，含 reason_type 涨停原因）、
block_top（涨停最多的 20 个概念及成分）。12-06 实测：最早能查 2025-11-21；
12-04、11-27、12-01 各取 3 次结果相同，主板代码和东财涨停池（zt.csv）一只不差。
只存主板（block_top 的涨停家数是同花顺给的全市场数，另存主板只数）。取不到只记日志，不影响复盘。
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from . import board, net, paths

BASE = 'https://data.10jqka.com.cn/dataapi/limit_up/'
FIELD = '199112,10,9001,330323,330324,330325,9002,330329,133971,133970,1968584,3475914,9003,9004'
FIRST = date(2025, 11, 21)          # 接口最早接受的日期
PAGE = 100
PAUSE = 0.3
CN = timezone(timedelta(hours=8))
STOCK_COLS = ['code', 'name', 'reason', 'high_days', 'limit_type', 'first_seal', 'last_seal', 'open_num',
              'seal_amount', 'pct']
BLOCK_COLS = ['rank', 'block', 'block_code', 'up_all', 'up_main', 'ladder_all', 'high', 'days', 'pct', 'main_codes']


class ThemeError(Exception):
    """回包和所查日期对不上，或者页数、只数不全。"""


def _code(num, market_id) -> str:
    # 同花顺 market_id：17 = 沪市，33 = 深市
    return board.to_code(num, 1 if int(market_id) == 17 else 0)


def _hm(ts) -> str:
    return datetime.fromtimestamp(int(ts), CN).strftime('%H:%M') if ts not in (None, '') else ''


def _get(endpoint: str, params: dict) -> dict:
    j = net.get_json(BASE + endpoint, params)
    if j.get('status_code') != 0:
        raise ThemeError(f"{endpoint}：{j.get('status_msg') or j.get('status_code')}")
    return j['data']


def fetch(day: date) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    """返回 (主板涨停股, 最强概念)。day 不是交易日（接口给的是别的日子）时返回 None。"""
    stamp = day.strftime('%Y%m%d')
    rows, page = [], 1
    while True:
        data = _get('limit_up_pool', {'page': page, 'limit': PAGE, 'field': FIELD, 'filter': 'HS,GEM2STAR',
                                      'order_field': '330324', 'order_type': '0', 'date': stamp})
        if str(data.get('date')) != stamp:
            return None
        batch = data.get('info')
        claimed = int(data['page']['total'])
        if not (0 <= claimed <= 10000) or (page > 1 and claimed != total):
            raise ThemeError(f'{day} 涨停池总数不合理或翻页时改变：{claimed}')
        total = claimed
        if not isinstance(batch, list) or len(batch) != min(PAGE, total - len(rows)):
            raise ThemeError(f'{day} 涨停池第 {page} 页不完整')
        rows.extend(batch)
        if page * PAGE >= total:
            break
        page += 1
        time.sleep(PAUSE)
    if len(rows) != total or len({r['code'] for r in rows}) != total:
        raise ThemeError(f'{day} 涨停池应有 {total} 只，取到 {len(rows)} 行')
    stocks = pd.DataFrame([{
        'code': _code(r['code'], r['market_id']), 'name': board.clean_name(r.get('name') or ''),
        'reason': r.get('reason_type') or '', 'high_days': r.get('high_days') or '',
        'limit_type': r.get('limit_up_type') or '', 'first_seal': _hm(r.get('first_limit_up_time')),
        'last_seal': _hm(r.get('last_limit_up_time')), 'open_num': r.get('open_num'),
        'seal_amount': r.get('order_amount'), 'pct': r.get('change_rate')} for r in rows], columns=STOCK_COLS)
    stocks = stocks[stocks['code'].map(board.is_main) & stocks['name'].map(board.tradable_name)]
    time.sleep(PAUSE)
    blocks = []
    ranking = _get('block_top', {'filter': 'HS,GEM2STAR', 'date': stamp})
    if not isinstance(ranking, list):
        raise ThemeError('最强概念未返回榜单')
    for i, b in enumerate(ranking, 1):
        members = b.get('stock_list')
        if not isinstance(members, list):
            raise ThemeError(f'{day} 概念 {b.get("name", "")} 缺成分名单')
        main = [c for c in (_code(s['code'], s['market_id']) for s in members) if board.is_main(c)]
        blocks.append({'rank': i, 'block': b.get('name') or '', 'block_code': b.get('code') or '',
                       'up_all': b.get('limit_up_num'), 'up_main': len(main),
                       'ladder_all': b.get('continuous_plate_num'), 'high': b.get('high') or '',
                       'days': b.get('days'), 'pct': b.get('change'), 'main_codes': ' '.join(main)})
    return stocks.sort_values('code', ignore_index=True), pd.DataFrame(blocks, columns=BLOCK_COLS)


def _paths(day: date):
    d = paths.DATA / 'themes'
    return d / f'{day}.csv', d / f'{day}_blocks.csv'


def have(day: date) -> bool:
    stocks, blocks = _paths(day)
    if not stocks.is_file() or not blocks.is_file():
        return False
    with blocks.open('rb') as stream:
        stream.readline()
        return bool(stream.readline()) or blocks.with_suffix('.empty').is_file()


def members(day):
    stock_path, block_path = _paths(day)
    stocks = pd.read_csv(stock_path, keep_default_na=False).set_index('code')
    blocks = pd.read_csv(block_path, keep_default_na=False, dtype={'block_code': str}).sort_values('rank')
    membership = blocks.assign(code=blocks.main_codes.str.split()).explode('code').dropna(subset='code')
    return stocks, blocks, membership


def _heat_snapshot(day):
    """有效概念即使主板涨停为零，也要保留它当日入榜的记录。"""
    if not have(day):
        return None, {}
    try:
        stocks, blocks, _ = members(day)
    except pd.errors.EmptyDataError:
        return None, {}
    if blocks.empty or not stocks.reason.str.strip().ne('').any():
        return None, {}
    eligible = set(stocks.index)
    groups = {(b.block_code, b.block): eligible.intersection(b.main_codes.split()) for b in blocks.itertuples()}
    return stocks, groups


def _heat_count(groups, code, name):
    for (other_code, other_name), stocks in groups.items():
        if code and other_code:
            if code == other_code:
                return len(stocks)
        elif name == other_name:
            return len(stocks)
    return None


def heat(days, boards) -> dict:
    """合并高度重合的概念；历史家数和连续入榜天数只看每行的主概念。"""
    history = []
    for day in days:
        stocks, groups = _heat_snapshot(day)
        history.append(groups)
    ok = [bool(groups) for groups in history]
    rows = []
    result = {'days': days, 'ok': ok, 'rows': rows}
    if not days or not ok[-1]:
        return result

    ranked = stocks.assign(boards=stocks.index.map(boards), first_seal=stocks.first_seal.replace('', pd.NA))
    ranked = ranked.reset_index().sort_values(['boards', 'first_seal', 'code'], ascending=[False, True, True])
    main_groups = []
    # groups 按同花顺 rank 插入，同家数时稳定排序保留这个次序。
    for (code, name), group in sorted(history[-1].items(), key=lambda item: -len(item[1])):
        if not group:
            continue
        overlap = next((row for row, main in zip(rows, main_groups) if len(group & main) * 5 >= len(group) * 4), None)
        if overlap is not None:
            overlap['also'].append(name)
            continue
        if len(rows) >= 8:
            continue
        counts = [_heat_count(past, code, name) for past in history]
        run = 0
        for count in reversed(counts):
            if count is None:
                break
            run += 1
        leaders = ranked[ranked.code.isin(group)].head(6)
        rows.append({'block': name, 'also': [], 'zt': counts, 'run': run,
                     'run_more': run == len(days) or not ok[-run-1], 'n': len(group),
                     'stocks': [dict(code=s.code, name=s.name, boards=int(s.boards) if pd.notna(s.boards) else None)
                                for s in leaders.itertuples()]})
        main_groups.append(group)
    return result


def annotate(day, lists):
    reason, concept = {}, {}
    if have(day):
        stocks, _, membership = members(day)
        reason = stocks.reason
        concept = membership.drop_duplicates('code').set_index('code').block.reindex(stocks.index)
    elif _paths(day)[0].is_file():
        reason = pd.read_csv(_paths(day)[0], keep_default_na=False).set_index('code').reason
    for key in ('first', 'ladder', 'top'):
        if key in lists:
            df = lists[key]
            lists[key] = df.assign(reason=df.code.map(reason).fillna(''), top_concept=df.code.map(concept).fillna(''))


def record(day: date, log) -> bool:
    """取并存下 day 这一天；已经存过就跳过。返回是否存在了（含之前存的）。"""
    if have(day):
        return True
    got = fetch(day)
    if got is None:
        log(f'{day} 同花顺涨停池给的是别的日子，不是交易日或还没出数，题材没记')
        return False
    for df, path in zip(got, _paths(day)):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + '.tmp')
        df.to_csv(tmp, index=False, encoding='utf-8-sig')
        tmp.replace(path)
    if got[1].empty:
        _paths(day)[1].with_suffix('.empty').touch()  # 明确的 []，区别于旧版将 null 存成的空表。
    log(f'{day} 题材已记：主板涨停 {len(got[0])} 只，最强概念「{got[1]["block"].iloc[0] if len(got[1]) else "—"}」')
    return True


def record_days(days, log) -> int:
    """逐天补记；某一天出错就停（接口多半整体不通），已记的照样留着。返回新记的天数。"""
    n = 0
    for day in days:
        if have(day):
            continue
        try:
            n += record(day, log)
        except Exception as exc:
            log(f'{day} 题材没记上（{type(exc).__name__}：{exc}），下次再补')
            break
        time.sleep(PAUSE)
    return n
