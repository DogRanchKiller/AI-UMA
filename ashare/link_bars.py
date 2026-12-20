"""分钟旁证。只读，默认回放 p0-1217，也可指定探针 JSON(.gz) 或通达信 sh600000.lc1/.lc5。

series 按来源、代码、周期分开。北京时间按结束时刻标记，09:30 为单列竞价。
分钟量为股，腾讯整手显示换算后仍有舍入误差。在线同花顺分时只有收盘价和量额。
"""
import csv
import gzip
import io
import json
import math
import os
import struct
from contextlib import redirect_stdout
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd

from . import bars, board, exchange_calendar, minute, net, paths, sources


_ONE = tuple(t for t in minute.SLOTS if t not in ('09:30', '13:00'))
_FIVE = _ONE[4::5]
_LC = struct.Struct('<HHfffffI4x')
_THS_FIELDS = ['1', '7', '8', '9', '11', '13', '19']


def _codes(codes):
    codes = tuple(dict.fromkeys([codes] if isinstance(codes, str) else codes))
    if any(not isinstance(c, str) or not c.isascii() or not board.is_main(c) for c in codes):
        raise ValueError('需要沪深主板代码，如 sh600000')
    return codes


def _bar(t, op, high, low, close, volume, amount):
    close, volume = float(close), float(volume)
    if not math.isfinite(close) or close <= 0 or not math.isfinite(volume) or volume < 0 or abs(volume-round(volume)) > .001:
        raise ValueError('价格或股数异常')
    if op is not None:
        op, high, low = map(float, (op, high, low))
        if not (0 < low <= op <= high and low <= close <= high and math.isfinite(high)):
            raise ValueError('开高低收异常')
    if amount is not None:
        amount = float(amount)
        if not math.isfinite(amount) or amount < 0 or (volume == 0) != (amount == 0):
            raise ValueError('成交量额异常')
    return dict(time=t, open=op, high=high, low=low, close=close, volume=round(volume), amount=amount)


def _decode(source, code, row):
    if source == 'qq':
        stamp, op, close, high, low, lots = row[:6]
        return stamp, (op, high, low, close, float(lots) * 100, None)
    if source == 'ths':
        ms, *fields = row
        if ms % 60000:
            raise ValueError('分钟未对齐')
        return datetime.fromtimestamp(ms / 1000, minute.BJ).strftime('%Y%m%d%H%M'), fields
    if source == 'baostock':
        day, stamp, symbol, *fields = row
        if (symbol != code[:2] + '.' + code[2:] or stamp[:8] != day.replace('-', '')
                or stamp[12:] != '00000'):
            raise ValueError('BaoStock 标识或时间异常')
        return stamp[:12], fields
    # 同花顺在线分时及通达信原档已经重排字段。
    return row


def _series(day, source, code, rows, *, at=None, period=1):
    cutoff = datetime.now(minute.BJ)
    if at:
        observed = datetime.fromisoformat(at)
        if observed.tzinfo is None:
            raise ValueError('采样时间缺时区')
        cutoff = min(cutoff, observed.astimezone(minute.BJ))
    prefix = day.replace('-', '')
    until = cutoff.strftime('%Y%m%d%H%M')
    auction = period == 1 and source != 'tdx'
    slots = (('09:30',) if auction else ()) + (_ONE if period == 1 else _FIVE)
    expected = [t for t in slots if prefix + t.replace(':', '') <= until]
    data, seen, invalid, forming = {}, set(), 0, 0
    for row in rows:
        try:
            stamp, fields = _decode(source, code, row)
            if len(stamp) != 12 or not stamp.isdigit():
                raise ValueError('时标异常')
            if stamp[:8] != prefix:
                continue
            t = stamp[8:10] + ':' + stamp[10:]
            if t not in slots:
                raise ValueError('交易时段或周期异常')
            if stamp > until:
                forming += 1
                continue
            if t in seen:
                data.pop(t, None)
                raise ValueError('重复时标')
            seen.add(t)
            data[t] = _bar(t, *fields)
        except (ValueError, TypeError, OverflowError, IndexError, KeyError, OSError):
            invalid += 1

    def result(freq, times, values):
        records = [values[t] for t in times if t in values]
        gaps = [t for t in times if t not in values]
        # 整段无量可能是停牌或采样不足，不能据此确认停牌，也不能冒充成交。
        empty = not any(r['volume'] for r in records)
        return dict(source='ths' if source == 'ths_time' else source, code=code, minutes=freq,
                    derived=freq != period, observed_at=at, expected=len(times), gaps=gaps,
                    status='no_trade' if empty and records else 'missing' if not records else
                    'partial' if gaps or invalid else 'ok', rows=[] if empty else records,
                    invalid=invalid, forming=forming, price_fields='close' if source == 'ths_time' else 'ohlc')

    out = [result(period, expected, data)]
    if period == 1:
        five = {}
        for i, t in enumerate(_FIVE):
            group = _ONE[i*5:i*5+5]
            if i == 0 and auction:
                group = ('09:30',) + group
            if any(k not in data for k in group):
                continue
            parts = [data[k] for k in group]
            full = parts[0]['open'] is not None
            amount = None if parts[0]['amount'] is None else math.fsum(r['amount'] for r in parts)
            five[t] = _bar(t, parts[0]['open'], max(r['high'] for r in parts) if full else None,
                           min(r['low'] for r in parts) if full else None, parts[-1]['close'],
                           sum(r['volume'] for r in parts), amount)
        out.append(result(5, [t for t in _FIVE if t in expected], five))
    return out


def _replay(day, codes, path):
    if path.suffix.lower() in ('.lc1', '.lc5'):
        code, = _codes([path.stem.lower()])
        if codes and code not in codes:
            raise ValueError('通达信文件代码不符')
        d = date.fromisoformat(day)
        target = (d.year - 2004) * 2048 + d.month * 100 + d.day
        rows = []
        for packed, hm, op, high, low, close, amount, shares in _LC.iter_unpack(path.read_bytes()):
            if packed == target:
                stamp = f'{d:%Y%m%d}{hm//60:02d}{hm%60:02d}'
                prices = [round(v, 2) for v in (op, high, low, close)]
                rows.append((stamp, (*prices, shares, amount)))
        return _series(day, 'tdx', code, rows, period=int(path.suffix[-1]))

    with (gzip.open if path.suffix == '.gz' else open)(path, 'rt', encoding='utf-8-sig') as f:
        probe = json.load(f)
    out = []
    # 0044 探针的无代码数组仅采了浦发。qq2/qq3 为同源重复入口，只取一次。
    for key, item in probe.items():
        if not isinstance(item, dict) or not isinstance(item.get('rows'), list) or item.get('status', 200) != 200:
            continue
        code = 'sh600000'
        if key in ('qq2', 'minute') or (key == 'qq3' and not probe.get('qq2', {}).get('rows')):
            source = 'qq'
        elif key == 'bs' and item.get('code') == item.get('login') == '0':
            source = 'baostock'
        elif key in ('ths', 'ths_prev'):
            source = 'ths'
        elif key.startswith('ths') and board.is_main(key[3:]):
            code, source = key[3:], 'ths'
            if item.get('code') != code[2:] or item.get('fields') != _THS_FIELDS:
                continue
        else:
            continue
        if key != 'bs' and not key.startswith(('thssh','thssz')):
            # 旧 P0 无代码时只有浦发一只，显式标识优先，不能覆盖成默认代码。
            symbols = {str(item[k]).lower() for k in ('code','symbol','stock') if item.get(k)}
            if symbols:
                code, = {('sh' if s.startswith('6') else 'sz')+s if len(s)==6 else s for s in symbols}
                if not board.is_main(code):
                    raise ValueError('分钟原件证券标识无效')
        if codes and code not in codes:
            continue
        at = item.get('at') or item.get('start') or item.get('received')
        if key in ('minute', 'ths') and not at:
            raise ValueError('盘中采样缺时标')
        group = _series(day, source, code, item['rows'], at=at, period=5 if source == 'baostock' else 1)
        if group[0]['status'] != 'missing' or group[0]['invalid']:
            out.extend(group)
    return out


def _web(source, code):
    if source == 'qq':
        payload = net.get_json('https://ifzq.gtimg.cn/appstock/app/kline/mkline',
                               {'param': f'{code},m1,,320'}, retries=1)
        if payload['code'] != 0:
            raise ValueError('腾讯分钟接口报错')
        return payload['data'][code]['m1']
    symbol = 'hs_' + code[2:]
    response = net._session(False).get(f'https://d.10jqka.com.cn/v6/time/{symbol}/last.js',
                                       headers={'Referer': 'https://q.10jqka.com.cn/'},
                                       timeout=net.TIMEOUT, allow_redirects=False)
    response.raise_for_status()
    data = json.loads(response.content.split(b'(', 1)[1].rsplit(b')', 1)[0])[symbol]
    rows = []
    for record in data['data'].split(';'):
        clock, close, amount, _, shares = record.split(',')
        # 13:00 与 13:01 重复，盘后另有成交，都不属连续交易分钟。
        if clock != '1300' and clock <= '1500':
            rows.append((data['date'] + clock, (None, None, None, close, shares, amount)))
    return rows


def _online(day, codes, series, issues):
    for code in codes:
        for source in ('qq', 'ths_time'):
            try:
                at = datetime.now(minute.BJ).isoformat()
                series.extend(_series(day, source, code, _web(source, code), at=at))
            except (OSError, KeyError, IndexError, TypeError, ValueError, OverflowError) as exc:
                issues.append(f'{source} {code} {type(exc).__name__}')
    # BaoStock SDK 会向标准输出写登录信息，避免混入命令行 JSON。
    try:
        with redirect_stdout(io.StringIO()), bars.bs_session() as bs:
            for code in codes:
                at = datetime.now(minute.BJ).isoformat()
                rs = bs.query_history_k_data_plus(code[:2] + '.' + code[2:],
                    'date,time,code,open,high,low,close,volume,amount', start_date=day, end_date=day,
                    frequency='5', adjustflag='3')
                rows = rs.get_data().values.tolist() if rs.error_code == '0' else []
                if rs.error_code != '0':
                    issues.append(f'BaoStock {code} 回包错误 {rs.error_code}')
                    continue
                series.extend(_series(day, 'baostock', code, rows, at=at, period=5))
    except (ImportError, OSError, ValueError, TypeError, AttributeError, IndexError) as exc:
        issues.append(f'BaoStock 不可用 {type(exc).__name__}')


def _reconcile(series):
    """逐时标引用完整原行，保留来源差异。五分钟只取各来源已闭合的整根。"""
    result = {}
    for index, item in enumerate(series):
        key = f"{item['code']}/{item['minutes']}"
        group = result.setdefault(key, dict(selected={}, gaps=set(), conflicts=[]))
        group['gaps'].update(item['gaps'])
        for row in item['rows']:
            t = row['time']
            if t not in group['selected']:
                group['selected'][t] = index
                continue
            first = group['selected'][t]
            other = next(r for r in series[first]['rows'] if r['time'] == t)
            changes = [k for k in ('open','high','low','close','volume','amount')
                       if row[k] is not None and other[k] is not None and row[k] != other[k]]
            if changes:
                group['conflicts'].append(dict(time=t, first=first, other=index, fields=changes))
    for group in result.values():
        group['gaps'] = sorted(group['gaps'] - group['selected'].keys())
    return result


def run(day, *, codes=(), online=False, file=None):
    """按日读取分钟数据。显式文件始终只读回放，联网需给出目标代码。"""
    d = date.fromisoformat(day)
    if str(d) != day:
        raise ValueError('日期格式 YYYY-MM-DD')
    codes = _codes(codes)
    series, issues = [], []
    live = online and file is None
    if exchange_calendar.is_session(d) is False:
        issues.append('非交易日')
    elif live:
        if codes:
            _online(day, codes, series, issues)
        else:
            issues.append('在线采集需要指定代码')
    else:
        root = paths.DATA / 'review/p0-1217'
        files = [Path(file)] if file else [root / f'pc-{key}.json.gz' for key in
                                            (('live',) if day == '2026-12-17' else ('check', 'probe'))]
        for path in files:
            try:
                series.extend(_replay(day, codes, path))
            except (OSError, ValueError, EOFError, TypeError, AttributeError, struct.error) as exc:
                issues.append(f'{path.name} 无法回放 {type(exc).__name__}')
    missing = sorted(set(codes) - {s['code'] for s in series if s['rows']})
    if not series and not issues:
        issues.append('没有对应日期和代码的分钟记录')
    status = 'missing' if not any(s['rows'] for s in series) else (
        'partial' if missing or issues or any(s['status'] != 'ok' for s in series) else 'ok')
    return dict(day=day, mode='online' if live else 'replay', status=status,
                units=dict(volume='股', amount='元', price='元'),
                series=series, reconciled=_reconcile(series), missing_codes=missing, issues=issues)


def tdx(codes):
    """读本机通达信批量快照导出 ASHARE_TDX_SNAPSHOT（UTF-8/GBK CSV 或制表符）。

    列为 code,name,trade_date,quote_time,open,high,low,close,preclose,volume,amount。
    日期 YYYY-MM-DD、时间 HH:MM:SS、成交量手、金额元。缺日期或秒级行情时标不入表。
    """
    wanted = set(_codes(codes))
    path = os.getenv('ASHARE_TDX_SNAPSHOT')
    columns = ['code', 'name', 'close', 'preclose', 'open', 'volume', 'high', 'low', 'pct',
               'amount', 'turnover', 'vol_ratio', 'trade_date', 'net_main', 'industry', 'quote_time']
    if not path or not Path(path).is_file():
        frame = pd.DataFrame(columns=columns)
        frame.attrs.update(partial=True, reason='通达信实时不可用，未配置带日期和报价秒数的 ASHARE_TDX_SNAPSHOT')
        return frame
    raw = Path(path).read_bytes()
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('gb18030')
    reader = csv.DictReader(io.StringIO(text), delimiter='\t' if '\t' in text.partition('\n')[0] else ',')
    fields = {'代码': 'code', '名称': 'name', '日期': 'trade_date', '时间': 'quote_time', '报价时间': 'quote_time',
              '今开': 'open', '最高': 'high', '最低': 'low', '现价': 'close', '昨收': 'preclose',
              '总量': 'volume', '总量(手)': 'volume', '金额(元)': 'amount'}
    reader.fieldnames = [fields.get(k.strip(), k.strip()) for k in reader.fieldnames or []]
    rows = []
    window, as_of = sources.snapshot_request.get()
    now = as_of or datetime.now(minute.BJ)
    if now.tzinfo:
        now = now.astimezone(minute.BJ).replace(tzinfo=None)
    for r in reader:
        try:
            code = r['code'].strip().lower()
            if len(code) == 6:
                code = ('sh' if code.startswith('6') else 'sz') + code
            if code not in wanted:
                continue
            stamp = r['trade_date'] + ' ' + r['quote_time']
            dt = datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S')
            if (dt.strftime('%Y-%m-%d %H:%M:%S') != stamp or r['quote_time'] == '00:00:00'
                    or dt > now or dt.date() != now.date() or exchange_calendar.is_session(dt.date()) is False
                    or (window and not window[0] <= dt.strftime('%H%M%S') < window[1])):
                continue
            bar = _bar(r['quote_time'], r['open'], r['high'], r['low'], r['close'],
                       Decimal(r['volume']) * 100, r['amount'])
            pre = float(r['preclose'])
            name = board.clean_name(r['name'] or '')
            if not name or name == '-' or not bar['volume'] or not math.isfinite(pre) or pre <= 0:
                continue
            bar['volume'] /= 100
            rows.append(dict(bar, code=code, name=name, trade_date=dt.date(), quote_time=r['quote_time'],
                             preclose=pre, pct=round((bar['close']/pre - 1)*100, 2), industry=''))
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError, InvalidOperation):
            continue
    frame = pd.DataFrame(rows, columns=columns).drop_duplicates().drop_duplicates('code', keep=False)
    for field in sources.NUMERIC:
        frame[field] = pd.to_numeric(frame[field])
    if len(frame) < len(wanted):
        frame.attrs.update(partial=True, reason='缺当日有效行情、成交、唯一代码或秒级时标')
    return frame.reset_index(drop=True)
