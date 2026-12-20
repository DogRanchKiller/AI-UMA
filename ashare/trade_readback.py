"""只读核对脱敏 gm 3.0.193 四表、补证及独立客户端快照。无 SDK 运行时依赖。

UTF-8 JSON 的 cash / positions / orders / fills 各含 account, asof, ok, complete,
skipped, total, rows。rows 只保留 _FIELDS 所列原字段，资金字典包成一行。
采集端逐账户独立确认成功、未跳过、全量及总数。get_orders 和
get_execution_reports 在账户查询失败时会 continue，不能凭列表推断这些值。
account_id、order_id、exec_id 预先一致替换为 acct-大写字母、O数字、F数字。
时刻序列化为带 +08:00 的 ISO 字符串，金额用元，数量用股。

evidence 是同账户同刻另行取得的补证。cny_currency 是已核实的人民币币种编号，
day_pnl 是当日盈亏，permissions 是市场列表，names 按持仓 symbol 给名称，
charges 按 exec_id 给 fee 和 tax（元），commission_basis 为 fee 或 fee+tax。
client 含 independent=true、complete=true 和 snapshot，后者是独立客户端导出
的 broker_account 格式（整数分）。文件只能核对内容，来源独立性需采集端保证。
"""
import csv
import hashlib
import io
import json
import re
from collections import Counter
from datetime import datetime
from decimal import Decimal, DecimalException
from pathlib import Path

from . import broker_account


# gm/pb/account_pb2.pyi 的 Cash、Position、Order、ExecRpt 字段白名单。
_FIELDS = {
    'cash': 'account_id currency nav market_value available order_frozen',
    'positions': 'account_id symbol side volume volume_today order_frozen available_now vwap price',
    'orders': ('account_id order_id symbol side order_business order_type price volume status '
               'filled_volume filled_amount filled_commission created_at'),
    'fills': ('account_id order_id exec_id symbol side order_business exec_type price volume '
              'amount commission created_at'),
}
# gm/enum.py。待撤、挂起、待报、待替换均保留为未决，Journal 会暂停。
_STATUS = {0: 'unknown', 1: 'accepted', 2: 'partial', 3: 'filled', 5: 'cancelled',
           6: 'unknown', 8: 'rejected', 9: 'unknown', 10: 'unknown', 14: 'unknown'}
_ERROR = '交易回读或客户端核对失败'


def _require(ok):
    if not ok:
        raise ValueError(_ERROR)


def _fields(row, fields):
    _require(type(row) is dict and row.keys() == set(fields.split()))


def _fen(value):
    # 直接从 JSON 词法值转换，不能先经二进制浮点或把不足一分的差异舍掉。
    _require(type(value) in (int, Decimal) or
             type(value) is str and re.fullmatch(r'-?[0-9]+(?:\.[0-9]+)?', value))
    amount = Decimal(value)
    _require(amount.is_finite() and amount == amount.quantize(Decimal('0.01')))
    return int(amount * 100)


def _code(symbol):
    _require(type(symbol) is str and re.fullmatch(r'(SHSE|SZSE)\.[0-9]{6}', symbol))
    return symbol[:2].lower() + symbol[5:]


def _tables(batch, proof):
    tables = {}
    for part, fields in _FIELDS.items():
        result = batch[part]
        _fields(result, 'account asof ok complete skipped total rows')
        _require(result['account'] == proof['account'] and result['asof'] == proof['asof'])
        _require(result['ok'] is True and result['complete'] is True and result['skipped'] is False)
        rows = result['rows']
        _require(type(rows) is list and type(result['total']) is int and len(rows) == result['total'])
        for row in rows:
            _fields(row, fields)
            _require(row['account_id'] == proof['account'])
        tables[part] = rows
    _require(len(tables['cash']) == 1)
    return tables


def _trades(tables, proof, asof):
    orders, fills, created = {}, [], {}
    amounts, commissions = Counter(), Counter()
    bought, frozen = Counter(), Counter()
    charges, basis = proof['charges'], proof['commission_basis']
    _require(type(charges) is dict and basis in ('fee', 'fee+tax'))
    for row in tables['orders']:
        oid, status, side = row['order_id'], row['status'], row['side']
        _require(type(oid) is str and oid not in orders)
        _require(type(status) is int and status in _STATUS and type(side) is int and side in (1, 2))
        _require(type(row['order_business']) is int and row['order_business'] == 0)
        _require(type(row['order_type']) is int and row['order_type'] == 1)
        created[oid] = broker_account._time(row['created_at'])
        _require(created[oid].date() == asof.date() and created[oid] <= asof)
        orders[oid] = dict(id=oid, code=_code(row['symbol']), side='buy' if side == 1 else 'sell',
                           price=_fen(row['price']), qty=row['volume'], status=_STATUS[status],
                           filled=row['filled_volume'])
        if side == 2 and status in (1, 2):
            frozen[row['symbol']] += row['volume'] - row['filled_volume']

    for row in tables['fills']:
        oid, fid = row['order_id'], row['exec_id']
        _require(type(row['exec_type']) is int and row['exec_type'] == 15)
        _require(type(row['order_business']) is int and row['order_business'] == 0)
        _require(type(row['side']) is int and row['side'] in (1, 2))
        parent = orders[oid]
        _require(_code(row['symbol']) == parent['code'] and (row['side'] == 1) == (parent['side'] == 'buy'))
        _require(created[oid] <= broker_account._time(row['created_at']) <= asof)
        _fields(charges[fid], 'fee tax')
        fee, tax = _fen(charges[fid]['fee']), _fen(charges[fid]['tax'])
        commission = _fen(row['commission'])
        _require(commission == (fee if basis == 'fee' else fee + tax))
        price, qty = _fen(row['price']), row['volume']
        _require(type(qty) is int and price * qty == _fen(row['amount']))
        amounts[oid] += price * qty
        commissions[oid] += commission
        if parent['side'] == 'buy':
            bought[row['symbol']] += qty
        fills.append(dict(id=fid, order_id=oid, qty=qty, price=price, fee=fee, tax=tax, at=row['created_at']))

    _require(len(charges) == len(fills) and charges.keys() == {f['id'] for f in fills})
    for row in tables['orders']:
        oid = row['order_id']
        _require(amounts[oid] == _fen(row['filled_amount']))
        _require(commissions[oid] == _fen(row['filled_commission']))
    return list(orders.values()), fills, bought, frozen


def _convert(tables, proof):
    cash = tables['cash'][0]
    _require(type(cash['currency']) is int and type(proof['cny_currency']) is int
             and cash['currency'] == proof['cny_currency'])
    # 普通人民币现金账户。Cash.pnl 是 nav - cum_inout，不能用于当日亏损上限。
    equity, available = _fen(cash['nav']), _fen(cash['available'])
    balance = equity - _fen(cash['market_value'])
    _require(balance == available + _fen(cash['order_frozen']))
    orders, fills, bought, frozen = _trades(tables, proof, broker_account._time(proof['asof']))
    positions, names = [], proof['names']
    _require(type(names) is dict and len(names) == len(tables['positions']))
    for row in tables['positions']:
        symbol = row['symbol']
        _require(type(row['side']) is int and row['side'] == 1)
        for field in ('volume', 'volume_today', 'order_frozen', 'available_now'):
            _require(type(row[field]) is int and row[field] >= 0)
        _require(row['volume_today'] == bought[symbol] and row['order_frozen'] >= frozen[symbol])
        _require(row['available_now'] <= row['volume'] - row['volume_today'] - row['order_frozen'])
        positions.append(dict(code=_code(symbol), name=names[symbol], qty=row['volume'],
                              sellable=row['available_now'], cost=_fen(row['vwap']), mark=_fen(row['price'])))
    return dict(account=proof['account'], asof=proof['asof'], cash=balance, available=available,
                equity=equity, pnl=_fen(proof['day_pnl']), permissions=proof['permissions'],
                positions=positions, orders=orders, fills=fills)


def _checked(data, now):
    snapshot = broker_account.validate_snapshot(data, now)
    # 回读必须一条对一条。顺序变化不影响比较或同一时刻重复同步。
    for part in ('permissions', 'positions', 'orders', 'fills'):
        _require(len(snapshot[part]) == len(data[part]))
    snapshot['permissions'].sort()
    for part, key in (('positions', 'code'), ('orders', 'id'), ('fills', 'id')):
        snapshot[part].sort(key=lambda row: row[key])
    return snapshot


class Adapter:
    def __init__(self, path):
        self.path = path

    def _batch(self):
        return json.loads(Path(self.path).read_text(encoding='utf-8-sig'), parse_float=Decimal,
                          object_pairs_hook=broker_account._object)

    def snapshot(self, now: datetime) -> dict:
        try:
            batch = self._batch()
            _fields(batch, 'cash positions orders fills evidence client')
            proof, client = batch['evidence'], batch['client']
            _fields(proof, 'account asof cny_currency day_pnl permissions names charges commission_basis')
            _fields(client, 'independent complete snapshot')
            _require(client['independent'] is True and client['complete'] is True)
            raw = _convert(_tables(batch, proof), proof)
            result = _checked(raw, now)
            _require(result == _checked(client['snapshot'], now))
            return result
        except (OSError, ValueError, KeyError, TypeError, DecimalException, OverflowError, RecursionError, csv.Error):
            pass
        raise ValueError(_ERROR)


# https://emt.18.cn/api/quant-help/file_order/scanner_v2_csv_guide.html
# 只接受已脱敏的输出副本。成交回报是追加文件，另外三份是整表刷新。
_CSV = {
    'cash': ('cash.csv', 'account_id nav market_value available order_frozen'),
    'positions': ('position.csv', 'account_id symbol side volume volume_today available_now vwap price'),
    'orders': ('order_status.csv', 'account_id order_id symbol order_business order_type price volume status '
               'filled_volume filled_amount created_at'),
    'fills': ('execution_report.csv', 'account_id order_id exec_id symbol order_business exec_type price '
              'volume amount created_at'),
}
_ALIASES = dict(market_val='market_value', ord_frozen='order_frozen', vol_today='volume_today',
                avl_now='available_now', order_biz='order_business', filled_vol='filled_volume',
                filled_amt='filled_amount')
_INTS = {'side', 'volume', 'volume_today', 'available_now', 'order_business', 'order_type', 'status',
         'filled_volume', 'exec_type'}


class CsvAdapter(Adapter):
    """用同目录的四张脱敏 CSV 和一份独立补证清单恢复只读批次。"""

    def _batch(self):
        manifest = super()._batch()
        _fields(manifest, 'tables evidence client frozen directions commissions order_commissions')
        _fields(manifest['tables'], 'cash positions orders fills')
        batch = dict(evidence=manifest['evidence'], client=manifest['client'])
        for part, (filename, fields) in _CSV.items():
            _fields(manifest['tables'][part], 'account asof ok complete skipped total sha256')
            meta = manifest['tables'][part].copy()
            raw = (Path(self.path).parent / filename).read_bytes()
            _require(meta.pop('sha256') == hashlib.sha256(raw).hexdigest())
            source = csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
            header = [_ALIASES.get(k, k) for k in next(source, [])]
            _require(len(set(header)) == len(header) and set(header) == set(fields.split()))
            rows = []
            for values in source:
                row = dict(zip(header, values, strict=True))
                for key in _INTS.intersection(row):
                    _require(re.fullmatch('[0-9]+', row[key]))
                    row[key] = int(row[key])
                if part == 'cash':
                    row['currency'] = batch['evidence']['cny_currency']
                elif part == 'positions':
                    row['order_frozen'] = manifest['frozen'][row['symbol']]
                else:
                    row['side'] = manifest['directions'][row['order_id']]
                    if part == 'orders':
                        row['filled_commission'] = manifest['order_commissions'][row['order_id']]
                    else:
                        row['commission'] = manifest['commissions'][row['exec_id']]
                rows.append(row)
            batch[part] = dict(meta, rows=rows)
        for key, part, column in [('directions','orders','order_id'), ('order_commissions','orders','order_id'),
                                  ('commissions','fills','exec_id'), ('frozen','positions','symbol')]:
            _require(type(manifest[key]) is dict and manifest[key].keys() == {r[column] for r in batch[part]['rows']})
        return batch
