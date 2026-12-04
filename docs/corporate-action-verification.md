# 阳光电源 2021-05-28 除息核验

2026-11-26 核验。**单笔权益已对上，冻结全市场预检仍阻断。** 证据包位于 `runs/corporate-300274-20210528/`。本次只在新目录保存资料，保留旧输出及缓存，未生成策略收益差值。

## 发行人公告与到账口径

阳光电源董事会《2020年度权益分派实施公告》2021－043。[深交所原文](https://disc.static.szse.cn/download/disc/disk02/finalpage/2021-05-21/6547df33-9b3c-4509-994d-f05de6fab4a0.PDF)和[巨潮原文](https://static.cninfo.com.cn/finalpage/2021-05-21/1210047102.PDF)下载后均为 100485 字节，SHA-256 均为 `985c04235d257dfaa58f713b688c01623487c44c2a2e2baa10e26b71bba6589f`。这是同一份发行人文件。包内有两份 PDF 与 `notice.txt` 的逐页文本。

| 项目 | 原文及口径 |
|---|---|
| 股东大会与实施公告 | 5月18日通过，董事会5月21日署名。巨潮公告 ID 1210047102，索引时间 2021-05-21 20:18:03（北京时间）。SDK 的4月27日是预案公告，实施日程以5月21日公告为准。 |
| 登记与除权除息 | 公告第二、三节：5月27日收市后登记在册，5月28日除权除息。 |
| 税前现金与股份 | 第一页：1,456,939,350 股为基数，每10股派人民币1.4元（含税），每股0.14元。不转增股本、不送红股，各为0股/原股。扣税依账户类型与持有期。 |
| 付款/到账 | 第四节：委托中国结算深圳分公司代派的 A 股现金红利于5月28日经托管机构直接划入股东资金账户。列明的5个账号由公司自行派发，原文没有逐户到账时间或交易凭条，亦无开盘前到账承诺。 |

## 独立分片和缓存验算

BaoStock SDK 0.9.4，`login()` 成功后调用 `query_dividend_data('sz.300274', year='2021', yearType='operate')`，遍历 `next()/get_row_data()`，结束时 `error_code=='0'`，返回1行。`sdk-query.json` 保留14个字段名和原字符串，`actions/sz300274.csv` 只作 CSV 序列化。`dividStocksPs='0.000000'`，`dividReserveToStockPs=''`，`dividStockMarketDate=''` 均保持原值。公告明文解释后两个字段为何不适用。税后区间未覆盖税前字段。

`ashare.corporate.load_actions(directory)` 接收独立样本目录。`data/raw/baostock_raw_v1/sz300274.csv` 5月27日未复权收盘88.50元，累计因子6.773513；5月28日累计因子6.784245。条款先给出参考价 `88.50-0.14=88.36`，缓存给出 `88.50×6.773513/6.784245=88.3600018130`，绝对差约0.000001813元，低于账本0.005001元容差。没有使用旧前复权价格推导权益。按100股登记持仓演示，原账本确认股数仍为100，在发放日收市结算税前14元，重复结算0元。演示持仓不代表历史组合实际股数。

项目根目录离线运行 `python -B -X utf8 runs/corporate-300274-20210528/verify.py`。脚本核对 PDF 指纹、原串、日期、真实行情和项目权益账本。`output/build_final.err` 第11–16、41–42行记录了另一轮 5184 面板、1913 日期且信号延至11月23日的失败。现存生产分片及 `_done.json` 均缺本股票2021年记录，尽管 `.div_targets.txt` 已有目标。本次隔离分片补上该事件，未写生产缓存，也不证明其它持仓事件已覆盖。

## 同窗同池预检与恢复

冻结目标为2019-01-02至2026-11-20的1912个交易日，5226个证券中5188只股票和4个指数入池，43个有效因子。四次已有隔离运行 `data/m2/runs/{coverage-check-01,verified-v2-check-01,verified-v2-check-02,verify-213106}/status.json` 全部阻断，无可复用的正式对比。实测 E 盘可用105664290816字节、物理内存可用47679172608字节。阻断发生在训练之前。

1. 实跑 `python -B scripts/14_m2_rebuild.py --run-id corporate-preflight-20261126-0043`，退出码2，默认目标目录创建返回 `WinError 5`。随后在允许写入的独占目录直接调用未修改脚本的同一 `execute(dest, False)`。冻结旧输出和元数据的哈希关卡通过，在 `verified-acquisition-v2/READY.json` 缺失时抛出 `FileNotFoundError`，证据见 `runs/corporate-300274-20210528/preflight/status.json`。没有调用训练。可从根目录复核：

```powershell
python -B -X utf8 -c "import runpy,tempfile; from pathlib import Path; p=Path('runs/corporate-300274-20210528'); d=Path(tempfile.mkdtemp(dir=p)).resolve(); runpy.run_path('scripts/14_m2_rebuild.py')['execute'](d,False)"
```

2. `data/m2/acquisition-20261122/verified-acquisition-v2/handoff-20261122T0621/` 下两份逐项清单和 `stage.json` 给出如下覆盖。当前文件盘点为53个行情回执、72个 SDK 行情包、1545个股年查询，与交接数量一致。

| 项目 | 已有 | 缺口 |
|---|---:|---:|
| 5226证券行情回执 | 53 | 5173，其中19个采集失败、5154个待查 |
| 5188股票 × 2018–2026九年权益查询 | 1545（1054次非空、491次查实为空） | 45147待查 |

`data/m2/diagnostics/missing-volume-amount-0621.csv` 列出99条原始行的量额缺项及其原包 SHA，例如 sh600006 的2022-05-25。应区分空串和数值零。两份交接覆盖表包含每项状态、可用证据及失败原因。独立样例不改变冻结 v2 已发布回执数。本地常规行情目录虽有5221个分片，冻结入池股票仍缺 sh600185、sh600567、sh688121、sh688496、sz002717，亦没有完整 v2 逐项出处。

3. 后续由有相应目录写权限的采集负责人从项目根目录运行 `python -B data/m2/acquisition-20261122/resume_v2.py check`，核对固定收集器和元数据。按空闲资源分别运行 `python -B data/m2/acquisition-20261122/resume_v2.py bars --max-network 20 --seconds 300` 与 `python -B data/m2/acquisition-20261122/resume_v2.py equity --max-network 50 --seconds 300`，逐段保留原件和失败，数据缺陷需供应方更正或有独立可审查的新契约。按冻结契约校验全部原始日期、全量股年覆盖、冲突及停牌证明；只有通过后才由采集方发布4份绑定摘要的清单和真实 `READY.json`。再以新 `--run-id` 预检，通过后另用新 ID 加 `--build`，由脚本验完日期、配置、完整池与产物再发布对照。当前没有可报告的同口径净值或收益差。
