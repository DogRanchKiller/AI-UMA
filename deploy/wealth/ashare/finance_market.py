"""离线核对 P0 探针和日档。day 是批次归属，source_day 才是来源给出的日期。

约定 market 是已确认资金来自新浪的项目日档；CSV 本身没有资金来源列。
腾讯榜单没有逐行时刻。抓取开始时间、日线日期都不能当成报价时间。
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import re

import pandas as pd


_BAR = ('open', 'high', 'low', 'close', 'volume', 'amount')
_PRICES = ('open', 'high', 'low', 'close')
_KEY = ('day', 'code', 'source')
_PROVENANCE = ('source_day', 'quoted_at', 'request_started_at', 'input_count', 'status')
_QUOTE = (*_KEY, *_PROVENANCE, 'name', 'state', *_PRICES, 'preclose', 'volume_shares', 'amount_yuan')
_FLOW = (*_KEY, *_PROVENANCE, 'reported_net_yuan', 'net_main_yuan', 'exceeds_amount')
_CHECK = ('day', 'code', 'rank_status', 'tdx_status', 'market_status', 'rank_total',
          'rank_unique', 'rank_total_ok', 'rank_tdx_close_match', 'volume_diff_shares',
          'amount_diff_yuan', 'volume_within_precision', 'amount_within_precision',
          'market_rank_close_match', 'market_tdx_ohlc_match', 'quote_tdx_close_match',
          'tickflow_tdx_close_match', 'tencent_flow_status', 'sina_flow_status',
          'flow_comparison', 'flow_usable')


def _code(value):
    text = str(value).strip().lower()
    if re.fullmatch(r'[0-9]{6}\.(sh|sz|bj)', text):
        text = text[-2:] + text[:6]
    elif re.fullmatch(r'[0-9]{6}', text):
        text = {'6': 'sh', '0': 'sz', '3': 'sz', '9': 'bj'}.get(text[0], '') + text
    if not re.fullmatch(r'(sh6[08]|sz[03]0|bj92)[0-9]{4}', text):
        raise ValueError(f'非探针 A 股代码: {text}')
    return text


def _number(value, multiplier=1):
    # 榜单成交量有小数手，直接乘浮点数再截整会丢一股。
    try:
        n = Decimal(str(value))
    except InvalidOperation:
        return None
    if not n.is_finite():
        return None
    return float(n * multiplier)


def _probe_rows(probe, day):
    """仅使用探针实际保留的列；不同接口的 volume 并非同一单位。"""
    daily = 'tdx' + day.replace('-', '')
    for key, block in probe.items():
        if block.get('status', 200) != 200 or 'rows' not in block:
            continue
        rows = block['rows']
        meta = {'request_started_at': block.get('start')}
        if key == 'rank':
            for code, row in rows.items():
                close, lots, amount, net, state, name, _ = row
                yield dict(meta, source='tencent_rank', code=code, close=close, volume=lots,
                           amount=_number(amount, 10000), net_main=_number(net, 10000),
                           state=state, name=name)
        elif key == daily:
            for code, row in rows.items():
                yield dict(meta, source='tdx', source_day=day, code=code,
                           **dict(zip(_BAR, row, strict=True)))
        elif key == 'quotes':
            for code, row in rows.items():
                stamp, close, volume, detail, _, _ = row
                try:
                    at = datetime.strptime(str(stamp), '%Y%m%d%H%M%S') if len(str(stamp)) == 14 else None
                except ValueError:
                    at = None
                fields = str(detail).split('/')
                # 普通报价中科创板的量为股，其余样本为手（与榜单的科创板小数手不同）。
                yield dict(meta, source='tencent_quote', code=code, close=close, volume=volume,
                           amount=fields[2] if len(fields) == 3 else None,
                           source_day=at.date().isoformat() if at else None,
                           quoted_at=at.isoformat() if at else None)
        elif re.fullmatch(r'tf[0-9]{6}\.(SH|SZ|BJ)', key):
            for i, stamp in enumerate(rows['timestamp']):
                local = datetime.fromtimestamp(stamp / 1000, timezone(timedelta(hours=8)))
                if local.date().isoformat() == day:
                    yield dict(meta, source='tickflow', source_day=day, code=key[2:],
                               **{field: rows[field][i] for field in _BAR if i < len(rows.get(field, ()))})


def _normalize(row, day):
    source, code = row['source'], _code(row['code'])
    shares = source == 'tdx' or (source == 'tencent_quote' and code.startswith('sh68'))
    volume = _number(row.get('volume'), 1 if shares else 100)
    amount = _number(row.get('amount'))
    prices = {k: _number(row.get(k)) for k in (*_PRICES, 'preclose')}
    state = row.get('state')
    source_day = row.get('source_day')
    if source != 'tencent_rank' and source_day != day:
        status = 'wrong_day'
    elif (volume is not None and (volume < 0 or not volume.is_integer())) or (amount is not None and amount < 0):
        status = 'invalid'
    elif state == 'S' and (volume or amount):
        status = 'invalid'
    elif state == 'S' or volume == amount == 0:
        status = 'suspended' if state == 'S' else 'no_trade'
        for k in ('open', 'high', 'low'):
            if prices[k] == 0:
                prices[k] = None
    elif None in (prices['close'], volume, amount):
        status = 'missing'
    elif min(prices['close'], volume, amount) <= 0:
        status = 'invalid'
    elif source in ('market', 'tdx', 'tickflow'):
        if any(prices[k] is None for k in _PRICES):
            status = 'missing'
        elif (0 < prices['low'] <= min(prices['open'], prices['close'])
              <= max(prices['open'], prices['close']) <= prices['high']):
            status = 'ok'
        else:
            status = 'invalid'
    else:
        status = 'ok'
    name = row.get('name')
    quote = dict(day=day, code=code, source=source, source_day=source_day,
                 quoted_at=row.get('quoted_at'), request_started_at=row.get('request_started_at'),
                 status=status, name=None if pd.isna(name) else str(name), state=state, **prices,
                 volume_shares=int(volume) if volume is not None and volume.is_integer() else None,
                 amount_yuan=amount)
    return quote, _number(row.get('net_main'))


def _flows(by_key, nets, conflicts):
    bj = [v for (source, code), v in nets.items() if source == 'tencent_rank'
          and code.startswith('bj') and v is not None]
    bj_zero = bool(bj) and not any(bj)
    for key, net in nets.items():
        source, code = key
        quote = by_key[key]
        amount = quote['amount_yuan']
        status = 'conflict' if key in conflicts else quote['status']
        # 日档缺开、高或低不妨碍核对已有收盘、量额及独立的资金字段。
        if status == 'missing' and all((quote[k] or 0) > 0 for k in ('close', 'volume_shares', 'amount_yuan')):
            status = 'ok'
        # 榜单金额以万元取整、净额以百元取整；新浪日档的成交额取整到元。
        tolerance = 5050 if source == 'tencent_rank' else 0.5
        exceeds = abs(net) > amount + tolerance if net is not None and amount is not None else None
        if status == 'ok':
            if net is None:
                status = 'missing'
            elif source == 'tencent_rank' and code.startswith('bj') and bj_zero:
                status = 'all_zero_bj'
            elif exceeds:
                status = 'exceeds_amount'
        yield {**{k: quote[k] for k in (*_KEY, *_PROVENANCE)},
               'source': 'sina' if source == 'market' else source, 'status': status,
               'reported_net_yuan': net, 'net_main_yuan': net if status == 'ok' else None,
               'exceeds_amount': exceeds}


def _comparable(left, right, fields):
    return all(q.get('status') in ('ok', 'missing') and all((q[k] or 0) > 0 for k in fields)
               for q in (left, right))


def _match(left, right, fields=('close',)):
    if not _comparable(left, right, fields):
        return None
    return all(left[k] == right[k] for k in fields)


def _checks(day, quotes, flows, total):
    unique = sum(source == 'tencent_rank' for source, _ in quotes)
    for code in sorted({code for _, code in quotes}):
        rank, tdx, market, qq, tf = (quotes.get((source, code), {}) for source in
                                    ('tencent_rank', 'tdx', 'market', 'tencent_quote', 'tickflow'))
        close_match = _match(rank, tdx)
        volume = amount = None
        if _comparable(rank, tdx, ('volume_shares',)):
            volume = abs(rank['volume_shares'] - tdx['volume_shares'])
        if _comparable(rank, tdx, ('amount_yuan',)):
            amount = round(abs(rank['amount_yuan'] - tdx['amount_yuan']), 2)
        a, b = (flows.get((source, code), {}) for source in ('tencent_rank', 'sina'))
        comparison = None
        # 保留日档原始方向统计，另用 flow_usable 区分清洗后可用的配对。
        if all(f.get('status') in ('ok', 'exceeds_amount') for f in (a, b)):
            x, y = a['reported_net_yuan'], b['reported_net_yuan']
            comparison = 'zero' if not x or not y else 'same' if (x > 0) == (y > 0) else 'opposite'
        yield (day, code, rank.get('status'), tdx.get('status'), market.get('status'),
               total, unique, total == unique if total is not None else None, close_match,
               volume, amount, volume <= (0 if code.startswith('sh68') else 50) if volume is not None else None,
               amount <= 5000 if amount is not None else None, _match(market, rank),
               _match(market, tdx, _PRICES), _match(qq, tdx), _match(tf, tdx),
               a.get('status'), b.get('status'), comparison, a.get('status') == b.get('status') == 'ok')


def build_market(probe: dict, market: pd.DataFrame, day: str) -> dict[str, pd.DataFrame]:
    """生成逐来源行情、资金和逐证券对照。只读输入，不请求、不写盘。

    两张来源表按 day/code/source 唯一。相同重复计数，冲突不择一；缺源时
    对照为 null。资金 reported_net_yuan 供追溯，net_main_yuan 只含可用值。
    """
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError('day 必须为 YYYY-MM-DD')
    rows = list(_probe_rows(probe, day))
    for row in market.to_dict('records'):
        stamp = row.get('trade_date')
        rows.append(dict(row, source='market', source_day=None if pd.isna(stamp) else str(stamp)))
    quotes, nets, conflicts = {}, {}, set()
    for row in rows:
        quote, net = _normalize(row, day)
        key = quote['source'], quote['code']
        if key in quotes:
            previous = quotes[key]
            previous['input_count'] += 1
            if any(previous[k] != v for k, v in quote.items()):
                previous.update(dict.fromkeys((*_PRICES, 'preclose', 'volume_shares', 'amount_yuan',
                                               'source_day', 'quoted_at', 'name', 'state')))
                previous['status'] = 'conflict'
            if key in nets and (previous['status'] == 'conflict' or nets[key] != net):
                conflicts.add(key)
                nets[key] = None
            continue
        quotes[key] = dict(quote, input_count=1)
        if key[0] in ('tencent_rank', 'market'):
            nets[key] = net

    # 同批普通报价全指向别日时，不能拿无日期的榜单匹配历史包。即便匹配也不借用报价时间。
    observed = {q['source_day'] for q in quotes.values() if q['source'] == 'tencent_quote' and q['source_day']}
    if observed and day not in observed:
        for q in quotes.values():
            if q['source'] == 'tencent_rank' and q['status'] != 'conflict':
                q['status'] = 'batch_date_conflict'
    flows = {(f['source'], f['code']): f for f in _flows(quotes, nets, conflicts)}
    total = probe.get('rank', {}).get('total')
    result = {'quotes': pd.DataFrame(quotes.values(), columns=_QUOTE),
              'flows': pd.DataFrame(flows.values(), columns=_FLOW),
              'checks': pd.DataFrame(_checks(day, quotes, flows, total), columns=_CHECK)}
    result['quotes']['volume_shares'] = result['quotes']['volume_shares'].astype('Int64')
    result['flows']['exceeds_amount'] = result['flows']['exceeds_amount'].astype('boolean')
    checks = result['checks']
    checks['volume_diff_shares'] = checks['volume_diff_shares'].astype('Int64')
    for field in _CHECK:
        if field.endswith(('_match', '_precision', '_ok', '_usable')):
            checks[field] = checks[field].astype('boolean')
    return result
