"""Offline single-event evidence check. Run from any directory with project Python."""
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys

import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from ashare import backtest, corporate

code = 'sz300274'
reg, ex = map(pd.Timestamp, ['2021-05-27', '2021-05-28'])
for filename in ('szse.pdf', 'cninfo.pdf'):
    assert hashlib.sha256((HERE / filename).read_bytes()).hexdigest() == '985c04235d257dfaa58f713b688c01623487c44c2a2e2baa10e26b71bba6589f'
query = json.loads((HERE / 'sdk-query.json').read_bytes())
rows = corporate.load_actions(HERE / 'actions')
assert query['fields'] == list(corporate.FIELDS) and query['rows'] == rows.values.tolist()
assert len(rows) == 1
row = rows.iloc[0]
assert (row.code, row.dividPlanDate, row.dividRegistDate, row.dividOperateDate, row.dividPayDate) == ('sz.300274', '2021-05-21', '2021-05-27', '2021-05-28', '2021-05-28')
bars = pd.read_csv(ROOT / 'data/raw/baostock_raw_v1/sz300274.csv', parse_dates=['date']).set_index('date').loc[reg:ex]
assert list(bars.index) == [reg, ex] and bars.code.eq(code).all()
mats = {key: bars[key].to_frame(code) for key in ('adj_factor', 'close')}
f0, f1 = bars.adj_factor
reference = bars.at[reg, 'close'] * f0 / f1
assert (bars.at[reg, 'close'], f0, f1) == (88.5, 6.773513, 6.784245)
terms = backtest._pick_terms([row.to_dict()], code, ex, reg, bars.at[reg, 'close'], f0, f1)
assert terms == (Decimal('0.14'), Decimal('0'), ex, None)
ledger = backtest._Entitlements(rows)
shares = {code: 100}  # Unit-position illustration; no claim to a historical holding.
ledger.at_open(ex, reg, mats, mats['adj_factor'].diff().ne(0), shares)
assert ledger.cash_due == [(ex, 14.0)] and ledger.stock_positions() == {}
assert shares == {code: 100} and ledger.applied == 1
assert ledger.settle_cash(ex) == 14 and ledger.settle_cash(ex) == 0
print(f'{code} {ex.date()} gross/share=0.14 shares/share=0 reference=88.36 factor_reference={reference:.10f} unit_position_100_gross=14')
