# data/inbox/：外部 CSV / Excel 入表

把从其他渠道拿到的数据放进 `data/inbox/`，取数脚本会按与网络来源相同的口径读取。原文件只读，不会被移动或改写。

```
data/inbox/
  bars/   个股或指数日线，一只证券一个文件     → python scripts/01_fetch.py --inbox
  ext/    股东户数 / 业绩预告 / 龙虎榜          → python scripts/09_fetch_ext.py（构建时同样合并）
```

支持 `.csv`（UTF-8，可带 BOM）、`.xlsx`（需 openpyxl）、`.xls`（需 xlrd）；这两个库未写进 requirements.txt，缺库时该文件拒收并写明原因。所有列先按文本读入，代码前导零不会丢。以 `~$` 或 `.` 开头的文件忽略。

## 合并规则

- 只做并集。已有记录一行都不改；同键同值折叠，同键不同值时**整份文件拒收**，不自行择一。
- 有任何一份被拒，命令以非零退出，日志写出文件名和第一处冲突。

## bars/：日线

文件名是证券代码：`sh600000.csv`、`600000.SH.xlsx`、`000001.csv`（纯六位只认 60/68/00/30 开头个股；指数必须带 `sh`/`sz` 前缀）。表内如有 `code` 列，必须与文件名是同一只证券。

| 规范列 | 可用中文列名 | 口径 |
|---|---|---|
| date | 日期、交易日期 | 交易日，不含周末 |
| open / high / low / close | 开盘(价)、最高(价)、最低(价)、收盘(价) | **不复权**原始价 |
| volume | 成交量(手) | 手；若给股数用 `volume_shares` 或 `成交量(股)`，自动 ÷100。两列只能给一列 |
| amount | 成交额、成交额(元) | 元，真实成交额，不是价×量 |
| adj_factor | 复权因子、累计复权因子 | 截至当日已生效的累计后复权乘数；指数必须全为 1 |

- 已有缓存时，外部文件必须与缓存至少有一个共同成交日，且 OHLC、量、额逐列一致（与 Tushare 接续同一容差）；外部复权因子按重叠日比例归一到缓存基准。只追加缓存没有的日期，这些行 `source=inbox`。
- 数值校验与网络来源相同：价格为正、OHLC 区间自洽、有量必有额。
- 导入时不联网，无法核对官方交易日历和停牌。下一次联网 `01_fetch.py` 会对整份缓存复核日历，并把含 inbox 行的缓存按跨源规则接续。

## ext/：外部增量数据

文件名以类别开头：`holder*.csv`、`forecast*.xlsx`、`lhb*.csv`。代码可写 `600000` 或 `sh600000`。

| 类别 | 主键 | 必需列 |
|---|---|---|
| holder 股东户数 | code, report_date | ann_date, holders, holder_chg_pct, avg_mv |
| forecast 业绩预告 | code, ann_date | report_date, fc_type（预增/略增/扭亏/…）, fc_amp |
| lhb 龙虎榜 | code, trade_date | lhb_net, lhb_buy, lhb_sell |

- 文件内主键不得重复。日期写 `2026-10-20` 或 `20261020`。
- inbox 行不写回 `data/cache/ext_*.csv`，每次读取时合并；删除 inbox 文件即撤回。
- 可见性规则不变：公告日（龙虎榜为上榜日）的**次一交易日**起才进入因子。
