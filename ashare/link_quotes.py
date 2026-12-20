"""多源核对。新浪逐股行情保留原始报价秒数，两家无日期榜单仅用于核对代码覆盖。"""
from __future__ import annotations

import math
import json
import re
import time
from datetime import datetime

import pandas as pd
import requests

from . import board, link_store, net, paths, sources

_QUOTE = 'https://hq.sinajs.cn/list='
_NODE = 'https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.'
_RANK = 'https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList'
_REFERER = {'sina': 'https://finance.sina.com.cn/', 'tencent': 'https://stockapp.finance.qq.com/'}
_INDICES = ('sh000001', 'sz399001', 'sz399006')
_COLUMNS = ['code', 'name', 'close', 'preclose', 'open', 'volume', 'high', 'low', 'pct',
            'amount', 'turnover', 'vol_ratio', 'trade_date', 'net_main', 'industry', 'quote_time']


def _get(provider, url, **params):
    # 每批或每页只请求一次，沿用项目直连会话，覆盖会话默认的东财 Referer。
    response = net._session(False).get(url, params=params, headers={'Referer': _REFERER[provider]},
                                       timeout=net.TIMEOUT, allow_redirects=False)
    if response.status_code != 200:
        raise requests.HTTPError(f'{provider} 行情 HTTP {response.status_code}', response=response)
    return response


def _quotes(text, wanted):
    seen, rows = set(), {}
    for line in text.split(';'):
        match = re.fullmatch(r'var\s+hq_str_((?:sh|sz)[0-9]{6})="([^"]*)"', line.strip())
        if not match or match[1] not in wanted:
            continue
        code, payload = match.groups()
        if code in seen:
            rows.pop(code, None)
            continue
        seen.add(code)
        fields = payload.split(',')
        if len(fields) < 32 or not fields[0].strip():
            continue
        stamp = fields[30] + ' ' + fields[31]
        if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}', stamp):
            continue
        try:
            at = datetime.fromisoformat(stamp)
            opening, prev, close, high, low, shares, amount = values = tuple(
                float(fields[i]) for i in (1, 2, 3, 4, 5, 8, 9))
        except ValueError:
            continue
        if (not all(map(math.isfinite, values)) or min(close, shares, amount) <= 0
                or not shares.is_integer() or fields[31] == '00:00:00'):
            continue
        rows[code] = dict(code=code, name=board.clean_name(fields[0]), close=close, preclose=prev,
                          open=opening, high=high, low=low, volume=shares / 100, amount=amount,
                          pct=round((close / prev - 1) * 100, 2) if prev > 0 else math.nan,
                          trade_date=at.date(), quote_time=fields[31], industry='')
    if not seen:
        raise ValueError('新浪回包没有请求的行情行')
    return rows.values()


def sina(codes: list[str], *, timed=False) -> pd.DataFrame:
    """按腾讯快照口径返回主板行情。量为手（保留零股），额为元，时段由调用方核对。"""
    codes = list(dict.fromkeys(c for c in codes if board.is_main(c)))
    rows = []
    partial = False
    for start in range(0, len(codes), 100):
        if start:
            time.sleep(0.2)
        batch = codes[start:start + 100]
        try:
            response = _get('sina', _QUOTE + ','.join(batch))
            received = link_store.now()
            rows.extend(dict(row, received_at=received) for row in _quotes(response.content.decode('gbk'), set(batch)))
        except (requests.RequestException, ValueError):
            if not rows:
                raise
            partial = True
            break
    frame = pd.DataFrame(rows, columns=[*_COLUMNS, 'received_at'] if timed else _COLUMNS)
    for field in sources.NUMERIC:
        frame[field] = pd.to_numeric(frame[field])
    if partial:
        frame.attrs['partial'] = True
    return frame


def indices(day, *, slot=None):
    """三大指数按整组核验，日档与在线报价分开留证。"""
    if slot:
        from . import link_router
        source = '腾讯'
        quotes = sources.qq_lines(list(_INDICES))
        now = datetime.now(link_store.BJ)
        if str(now.date()) != day or link_router.slot_at(now) != slot:
            raise ValueError('指数接收时已跨档')
        rows = []
        for code, v in quotes:
            if code not in _INDICES or v[2] != code[2:] or len(v[30]) != 14:
                raise ValueError('指数标识或日期异常')
            stamp = datetime.strptime(v[30], '%Y%m%d%H%M%S').replace(tzinfo=link_store.BJ)
            lag = (now-stamp).total_seconds()
            if str(stamp.date()) != day or link_router.slot_at(stamp) != slot or lag < 0 or slot == 'intraday' and lag >= 61:
                raise ValueError('指数时标不符')
            rows.append(dict(code=code, name=v[1], close=float(v[3]), pct=float(v[32]), at=stamp.isoformat()))
    else:
        archive = paths.day_dir(day)/'summary.json'
        source, key = '日档整批', 'indices'
        if not archive.is_file():
            archive = paths.DATA/'supplement-close'/f'{day}-sources'/'indices.json'
            source, key = '事后补取', 'rows'
        if not archive.is_file():
            return dict(source=None, rows=[])
        data = json.loads(archive.read_bytes())
        if data['day'] != day:
            raise ValueError('指数交易日不符')
        rows = data.get(key) or []
    if rows and (sorted(r['code'] for r in rows) != list(_INDICES) or any(
            not (math.isfinite(r['close']) and r['close'] > 0 and math.isfinite(r['pct'])) for r in rows)):
        raise ValueError('三大指数不完整或数值异常')
    return dict(source=source, rows=rows)


def _count(raw):
    if not re.fullmatch(r'[0-9]{1,4}', str(raw)) or not 0 < int(raw) <= 8000:
        raise ValueError('榜单总数无效或超过 8000')
    return int(raw)


def _page_codes(rows, provider, page, expected):
    where = f'{provider} 第 {page} 页'
    if not isinstance(rows, list) or len(rows) != expected:
        raise ValueError(f'{where} 行数不符，预期 {expected} 行')
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(f'{where} 行格式错误')
        code = row.get('code')
        if provider == 'sina':
            symbol = row.get('symbol') or row.get('symbols')
            if not isinstance(symbol, str) or code != symbol[2:]:
                raise ValueError(f'{where} 代码与市场标识不符')
            code = symbol
        if not isinstance(code, str) or not re.fullmatch(r'(sh|sz|bj)[0-9]{6}', code):
            raise ValueError(f'{where} 代码无效')
        yield code


def coverage(provider: str) -> dict:
    """单轮取齐来源原始范围，含停牌及非主板。分页不完整抛错，禁止用榜单填行情。"""
    if provider not in _REFERER:
        raise ValueError('provider 只能是 sina 或 tencent')
    is_sina = provider == 'sina'
    size = 100 if is_sina else 200
    count_url = _NODE + 'getHQNodeStockCount'
    total = _count(_get(provider, count_url, node='hs_a').json()) if is_sina else None
    codes = set()
    page = 0
    while total is None or page * size < total:
        offset = page * size
        if page or is_sina:
            time.sleep(0.2 if is_sina else 0.5)
        page += 1
        if is_sina:
            rows = _get(provider, _NODE + 'getHQNodeData', node='hs_a', sort='code', asc=1,
                        num=size, page=page).json()
        else:
            reply = _get(provider, _RANK, _appver='11.17.0', board_code='aStock', sort_type='price',
                         direct='down', offset=offset, count=size).json()
            if not isinstance(reply, dict) or reply.get('code') != 0 or not isinstance(reply.get('data'), dict):
                raise ValueError(f'腾讯榜单第 {page} 页报错或缺 data')
            data = reply['data']
            current = _count(data.get('total'))
            if total is not None and current != total:
                raise ValueError(f'腾讯榜单第 {page} 页总数变化 {total} → {current}')
            total, rows = current, data.get('rank_list')
        for code in _page_codes(rows, provider, page, min(size, total - offset)):
            if code in codes:
                raise ValueError(f'{provider} 第 {page} 页重复代码 {code}，覆盖不完整')
            codes.add(code)
    if is_sina:
        time.sleep(0.2)
        if _count(_get(provider, count_url, node='hs_a').json()) != total:
            raise ValueError('新浪榜单首尾总数变化')
    return dict(provider=provider, total=total, pages=page, unique=len(codes), codes=sorted(codes))
