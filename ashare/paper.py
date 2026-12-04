"""模拟操盘：把模型信号翻译成可执行的下单清单，并用真实行情推进账户。

**这是模拟盘**：不连接券商、不下真单、不使用任何资金账户。它的作用是把
`output/signal.json` 里「买什么、各占多少」变成「买多少股、花多少钱、扣多少费」，
并按同一份行情逐日结算，让使用者看到这套信号如果真的按规则执行会赚多少、亏多少。

几条与回测保持一致的口径：

* 成交价用下一交易日原价开盘加滑点（买入上浮、卖出下浮），不假设能拿到更优价格。
* 费用：佣金万 2.5、单笔最低 5 元；印花税卖出千分之 0.5；滑点千分之 1。
* 只做整手（100 股），买不起一手就不买，不凑数。
* 卖出先于买入，卖出释放的现金才能用于买入。
* 信号里的 `weight_pct` 是逆波动加权后的目标权重，不是等权。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path

LOT = 100
COMMISSION = 0.00025
MIN_COMMISSION = 5.0
STAMP_TAX = 0.0005
SLIPPAGE = 0.001


def buy_amount(shares: int, price: float) -> float:
    """按含滑点的成交价计算买入金额。"""
    return round(shares * price * (1 + SLIPPAGE), 2)


def sell_amount(shares: int, price: float) -> float:
    """按含滑点的成交价计算卖出金额。"""
    return round(shares * price * (1 - SLIPPAGE), 2)


def commission(amount: float, *, side: str) -> float:
    """佣金 + 卖出印花税；买入不收印花税。"""
    fee = max(amount * COMMISSION, MIN_COMMISSION)
    if side == 'sell':
        fee += amount * STAMP_TAX
    return round(fee, 2)


def lots_for(budget: float, price: float) -> int:
    """在预算内能买到的整手股数；价格非法或预算不足一手时返回 0。"""
    if price is None or price <= 0 or budget <= 0:
        return 0
    per_lot = price * (1 + SLIPPAGE) * LOT
    return int(budget // per_lot) * LOT


@dataclass
class Order:
    """一张待执行/已执行的下单清单条目。"""

    code: str
    name: str
    side: str           # buy / sell
    shares: int
    price: float        # 参考价（未复权开盘）
    amount: float       # 含滑点金额
    fee: float
    weight_pct: float = 0.0
    note: str = ''


@dataclass
class Account:
    """模拟账户：现金 + 持仓（股数、成本价）。"""

    capital: float
    cash: float
    positions: dict = field(default_factory=dict)   # code -> {shares, cost, name}
    signal_date: str = ''
    updated: str = ''

    @classmethod
    def from_dict(cls, data: dict) -> 'Account':
        return cls(
            capital=float(data.get('capital', 0.0)),
            cash=float(data.get('cash', 0.0)),
            positions={k: dict(v) for k, v in (data.get('positions') or {}).items()},
            signal_date=str(data.get('signal_date', '')),
            updated=str(data.get('updated', '')),
        )

    def to_dict(self) -> dict:
        return asdict(self)

    def holdings_value(self, prices: dict) -> float:
        """持仓市值；缺价的股票按成本价计，并在 missing_prices 里单独报告。"""
        total = 0.0
        for code, pos in self.positions.items():
            price = prices.get(code)
            total += pos['shares'] * (price if price else pos['cost'])
        return round(total, 2)

    def equity(self, prices: dict) -> float:
        return round(self.cash + self.holdings_value(prices), 2)

    def missing_prices(self, prices: dict) -> list[str]:
        return [code for code in self.positions if not prices.get(code)]


def plan_trades(signal: dict, prices: dict, account: Account | None,
                allow_buy: bool = True, min_amount: float = 0.0, *, blocked=None) -> tuple[list[Order], list[Order], list[str]]:
    """按信号算出卖出与买入清单，以及无法处理的说明。

    返回 (sells, buys, notes)。卖出清单先执行，释放的现金才用于买入；
    传入 account=None 时视为空仓起步，只算买入清单。
    """
    blocked = blocked or {}
    notes: list[str] = []
    targets = {row['code']: row for row in signal.get('buy') or []}
    account = account or Account(capital=0.0, cash=0.0, positions={})
    equity = account.equity(prices) or account.cash

    sells: list[Order] = []
    for code, pos in list(account.positions.items()):
        price = prices.get(code)
        if not price:
            notes.append(f'{code} 缺当日价格，持仓暂不处理')
            continue
        if code in targets and pos['shares'] > 0:
            continue
        if blocked.get(code, (False, False))[1]:
            notes.append(f'{code} 开盘不可卖，保留持仓')
            continue
        shares = pos['shares']
        amount = sell_amount(shares, price)
        sells.append(Order(code, pos.get('name', code), 'sell', shares, price, amount,
                           commission(amount, side='sell'), note='不在本期名单，清仓'))

    cash = account.cash + sum(o.amount - o.fee for o in sells)

    buys: list[Order] = []
    if not allow_buy:
        if targets:
            notes.append('市场闸门关闭：按规则不新建仓，本期只列清单不买入')
        return sells, buys, notes

    for code, row in targets.items():
        if blocked.get(code, (False, False))[0]:
            notes.append(f'{code} 开盘不可买，跳过')
            continue
        price = prices.get(code)
        if not price:
            notes.append(f'{code} 缺当日价格，跳过买入')
            continue
        held = account.positions.get(code, {}).get('shares', 0)
        weight = float(row.get('weight_pct') or 0.0) / 100.0
        target_value = equity * weight
        gap = target_value - held * price
        if gap <= 0:
            continue
        budget = min(gap, cash)
        shares = lots_for(budget, price)
        if shares <= 0:
            notes.append(f'{code} 可用现金不足一手，跳过')
            continue
        amount = buy_amount(shares, price)
        fee = commission(amount, side='buy')
        if amount + fee > cash:
            shares = lots_for(cash - fee, price)
            if shares <= 0:
                notes.append(f'{code} 扣费后不足一手，跳过')
                continue
            amount = buy_amount(shares, price)
            fee = commission(amount, side='buy')
        if amount + fee < min_amount:
            continue
        buys.append(Order(code, row.get('name', code), 'buy', shares, price, amount, fee,
                          round(weight * 100, 2)))
        cash -= amount + fee

    return sells, buys, notes


def apply_orders(account: Account, orders: list[Order], prices: dict) -> Account:
    """把已成交清单记到账户上，返回新账户（不改原对象）。"""
    cash = account.cash
    positions = {code: dict(pos) for code, pos in account.positions.items()}
    for order in orders:
        if order.side == 'buy':
            cash -= order.amount + order.fee
            pos = positions.get(order.code)
            if pos:
                total_shares = pos['shares'] + order.shares
                pos['cost'] = round((pos['cost'] * pos['shares'] + order.amount + order.fee)
                                    / total_shares, 4)
                pos['shares'] = total_shares
            else:
                positions[order.code] = {
                    'shares': order.shares,
                    'cost': round((order.amount + order.fee) / order.shares, 4),
                    'name': order.name,
                }
        else:
            cash += order.amount - order.fee
            pos = positions.get(order.code)
            if pos:
                pos['shares'] -= order.shares
                if pos['shares'] <= 0:
                    positions.pop(order.code, None)
    return Account(capital=account.capital, cash=round(cash, 2), positions=positions,
                   signal_date=account.signal_date, updated=account.updated)


def position_rows(account: Account, prices: dict) -> list[dict]:
    """持仓明细：股数、成本、现价、浮动盈亏。"""
    rows = []
    for code, pos in account.positions.items():
        price = prices.get(code) or pos['cost']
        value = pos['shares'] * price
        pnl = value - pos['shares'] * pos['cost']
        rows.append({
            'code': code, 'name': pos.get('name', code), 'shares': pos['shares'],
            'cost': round(pos['cost'], 3), 'price': round(price, 3),
            'value': round(value, 2), 'pnl': round(pnl, 2),
            'pnl_pct': round(pnl / (pos['shares'] * pos['cost']) * 100, 2) if pos['cost'] else 0.0,
        })
    return sorted(rows, key=lambda row: -row['value'])


def order_rows(orders: list[Order]) -> list[dict]:
    return [asdict(order) for order in orders]


def load_account(path: Path) -> Account | None:
    """读模拟账户；文件缺失或损坏时返回 None，由调用方决定是否重新开始。"""
    path = Path(path)
    if not path.exists():
        return None
    try:
        return Account.from_dict(json.loads(path.read_text(encoding='utf-8')))
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None


def save_account(path: Path, account: Account) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    account.updated = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
    path.write_text(json.dumps(account.to_dict(), ensure_ascii=False, indent=2), encoding='utf-8')


def append_csv(path: Path, row: dict, columns: list[str]) -> None:
    """追加一行 CSV；首次写入带表头。"""
    import csv
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open('a', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction='ignore')
        if new:
            writer.writeheader()
        writer.writerow({col: row.get(col, '') for col in columns})


def upsert_csv(path: Path, row: dict, columns: list[str], key: str = 'date') -> None:
    """按 key 覆盖写一行：同一天多次运行（计划任务 + 手动）只保留最后一次。

    净值曲线按天出点，重复记账会把同一天画成多个点；成交流水仍用 append_csv。
    """
    import csv
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    kept: list[dict] = []
    if path.exists():
        with path.open(newline='', encoding='utf-8') as handle:
            kept = [r for r in csv.DictReader(handle) if r.get(key) != str(row.get(key))]
    kept.append({col: row.get(col, '') for col in columns})
    tmp = path.with_suffix(path.suffix + '.tmp')
    with tmp.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(kept)
    tmp.replace(path)
