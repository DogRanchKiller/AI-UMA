# S7 离线队列

从含旧研究原件的**项目根目录**用 Python 3.12 运行：

```powershell
$py = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
$cli = 'data/wt/m4-1225/scripts/v3_queue.py'
& $py -X utf8 -B $cli
& $py -X utf8 -B $cli data/release/v3-1226/queue/输入/登记.json
```

每次只交一份 UTF-8 JSON。输出限 `data/release/v3-1226/queue/`：`进度.md`、当天 `YYYY-MM-DD.md`、`queue.json`、新增事件的只写一次副本 `events/`。无参重放并核对证据摘要，不产生新尝试。输入和引用文件须原地留存；证据变动时命令失败，旧快照不代表新评估。首次从两份登记稿、两份结论和两份计算 JSON 校验导入四次淘汰，`history` 旧数字为小数，空对照不补零。历史看过的后段不当独立。

## 第二轮录入顺序（主会话）

首轮三题五次尝试均已淘汰。第二轮另计 **S10 横盘后启动 → S11 逆势强股 → S04 断板反包**，每题一组，累计最多八次。重放保留首轮，第二轮登记校验首轮两个 S02 事件的字节摘要。`queue.json.progress` 的 `first_topics/first_attempts` 是首轮题数/尝试数，`second_topics` 是本轮按序已登记编号，`second_limit` 是本轮题额，`next_topic` 是当前可登记编号（`null` 表示当前不能新增），`total_attempts` 是累计尝试。以版本状态和实交证据区分授权、登记、封存、结算及通过。

1. `register`：用下方登记模板，新增 `"round":2`、`"mode":"dual_lots"`，替换本题 `topic` 和全部登记信息，`groups` 仅一项。`source`/`sha256` 指本题事前登记原稿，不复制 S02 登记。`terms`、`criteria` 与模板完全相同。自动沿用已核验的 S02 统一交易口径和裁决 01。跨轮比对登记摘要、规范化题名及规则，文本去空白、统一宽度和大小写；`novelty` 写明同义机制查重范围和差异。完全相同的登记重交不增加尝试。
2. **在看收益前**封存全量历史信号日。填合资格 A 信号日，升序不重复，含会因账户占用而跳过的日期。只交日期，不交手数、退出或收益：

   ```json
   {"op":"history_plan","version":"登记回显版本","confirmed":true,
    "manifest":{"signals":["2018-01-02","2024-12-31","2025-01-02"]}}
   ```

3. 完整评估前提交一次 `implementation`：`{"op":"implementation","version":"登记回显版本","confirmed":true,"files":{"项目内相对路径/选股.py":"源码字节 SHA-256"}}`。列全实际参与选股的 Python 源码，队列核实原始字节并按版本只写一次 `queue/implementations/<version>.json`（路径到 Base64 原始字节的映射）。重放对照事件逐项核验副本，活动版本还核验当前源码。已淘汰或正式通过后不再依赖工作源码，仍必须保留事件、输入、登记、结论和源码副本。此规则也适用 `shared`。不执行副本。
4. `history`：按下方双档格式，增加 `engine`（复制该版本 `engine`），`plan` 原样复制该版本 `history_plan`，第二轮只有 `signals` 一套 `count/first/last/sha256`。一次交齐全部信号、各档实际开批及独立方 `checked_dates`。两档从同一计划各自滚动，按本档真实占用推导下一批，不因对方晚卖而跳批。删信号、漏批、拿交集、未核实日期、实现不符均不能晋级。前后段均合格最多为历史候选；独立和前向仍为零。
5. 失败可直接用下方 `conclusion` 引用该题实际结论原件及摘要，`status:"淘汰"`、`confirmed:true`、`reason` 说明核实结果；无需虚构历史或实现。待核不能开放下一题。上一题淘汰或完整历史合格后才可按序登记下一题，额满停止。

各次输入使用不同文件名并留存。2018–2024 年日历只读 `data/research/m3b-1225/round2-1226/calendar/sessions.json`，1699 日，字节 SHA-256 `8442c8952e97e9a74a14693673c8a11ead5468a3b6018464a6bb7122465761ad`；2025–2027 年使用项目日历。普通历史首尾、第二轮信号日、双档信号与对照的连续估值日均核对。缺原件、摘要不符或未知日期会拒绝，不能用工作日推算。

## 登记与结论模板（首轮 S02 只重放）

S02 已登记并以淘汰结案，**不要重交登记或追加事件**。下方为字段说明。每次重放从原登记 `data` 提取 `统一口径.md SHA-256 <64位小写摘要>`，核实登记稿同目录的统一口径、其中引用的登记摘要，以及 `裁决-01-两档批次.md`（`a6108e4b2fffccfb3c87d679096ebcddca9792617103036726af4a4770f7e752`）。原事件和版本号不变。缺文件或摘要不符时停止。

先查原登记时间、旧清单、同义规则和数据时点。候选表仅提示，不作立项凭据。只有原团队确已在看结果前封存登记、当事人核实后，才把下列占位内容替换为原文信息，`prior_confirmed` 和 `confirmed` 置为 `true`。`source` 为相对项目根路径，`sha256` 为该原件字节摘要（小写）。外部登记只引用原稿，不补写本机事前登记；原稿不能证明时序就停。一次提交全部组，首轮仅三题，每题至多三组，组名不是版本号。相同输入重跑不重复；程序比较规范化的规则文本，语义查重由登记人确认。

```json
{
  "op":"register", "topic":"S02", "origin":"外部导入", "registered":"YYYY-MM-DD",
  "name":"原题", "owner":"原负责人", "reason":"现象和机制", "novelty":"查重范围与机制差异",
  "data":"当时可得数据及版本", "trade":"买卖、可成交和分段标准", "counter":"推翻条件与反证",
  "groups":{"原组号":"完整规则及参数"}, "source":"原登记稿路径", "sha256":"原登记稿摘要",
  "prior_confirmed":false, "confirmed":false,
  "terms":{"fee_pct":0.3,"stress_pct":0.7,"market":"同日主板随机","base":"同日四榜去重"},
  "criteria":{"history_n":60,"holdout_n":20,"forward_n":20,"max_drawdown":10,"min_net":0,"min_stress":0,"beat_base":true,"beat_market":true,"check_latest":true,"trim_pct":5,"require_positive_trimmed":true}
}
```

命令回显每组 `version`，也可从 `queue.json` 的 `attempts` 读取。拿到真实结论后，按组提交下列独立事件。`status` 只接收 `淘汰` 或 `待核`，逐批待补、不能判断均记待核；不接受手填通过。已结案不能覆盖。没有结论就只保留登记。

```json
{"op":"conclusion","version":"回显版本","source":"结论原件路径","sha256":"结论原件摘要","confirmed":false,"status":"待核","reason":"按原稿说明证据或缺口"}
```

## 新证据如何评估

其余事件文件本身就是证据，不写 `source`、`sha256`，入口自动绑定其相对路径和摘要。公共字段为 `op`、`version`、`confirmed:true`，仅在已核实来源和口径时提交。脚本校验结构、时间和数值，不能自行鉴定提供者身份、原件真实性或研究语义。无任务调度，不生成交易信号。

### 全量历史计划先于逐批结果

每个版本先单独提交一次 `history_plan`，按完整原档列批次，不带收益。该事件封存后不能缩短、补长或替换。每个 `history` 的 `plan` 原样复制 `queue.json` 对应版本的 `history_plan`：`count` 是全量批数，`first`、`last` 均指**信号日**，`sha256` 是完整有序清单的 `ashare.evo_store.digest`（按键排序、紧凑 JSON、默认 ASCII 转义、UTF-8 字节 SHA-256）。每次都用封存事件重建计划，不能按本次交的子集重填。漏计划、错摘要、跳批或换日期会拒绝该次输入。首次清单是否穷尽原始行情须由提交者对原档核实，队列能验证的是此前封存的范围。

普通模式清单每行为 `[批号,信号日,结算日]`。两端都须为交易日，周末、休市日拒绝；日历未覆盖的工作日提示「历史交易日未核实」，留待核实后再交。以下仅演示两批，未满足 60 批门槛：

```json
{"op":"history_plan","version":"原版本","confirmed":true,
 "manifest":[["b1","2025-01-02","2025-01-03"],["b2","2025-01-06","2025-01-07"]]}
```

### S02 独立整手账户 `dual_lots`（裁决 01）

首轮 S02 的 `history_plan.manifest` 为对象：`signals` 列所有合资格信号日字符串，`normal` 和 `stress` 各列本档完整的 `[信号日,占用末日]` 数组。分别计算三套 `count/first/last/sha256`。第二轮计划只列 `signals`。只在原机制和反证均核实、两方完成同档对账后，一次提交完整 `history`。非通过结论仍用上面的 `conclusion`。不接受 `rows`、按比例推算压力收益或只保留两档共同批次。以下为首轮字段示意，空数组不能通过。`terms` 用原登记对象；`ruling` 填上方裁决完整摘要。

```json
{"op":"history","version":"原版本","mode":"dual_lots","ruling":"裁决摘要","terms":{},"plan":{"signals":{},"normal":{},"stress":{}},
 "confirmed":false,"complete_signals":false,"mechanism_passed":false,"counter_checked":false,"criteria_met":false,
 "signals":[],"normal":[],"stress":[],"checked_dates":{"normal":[],"stress":[]}}
```

- 五个确认字段须据实为 `true`，分别确认来源、全量信号、原假设、独立反证及其他登记要求。`signals` 按日期列**所有**合资格 A 信号日，包含某档已占用跳过的日期。每项为 `start`（信号日）、`days`（D+1 起连续市场交易日，至少覆盖 D+2 及实际退出日）、`candidates`（完整代码数组）、`picks`（按代码拼信号日算 SHA-256 升序取前四）。
- 每个 `pick` 填 `code`、`reason`（`可买`、`停牌`、`转ST`、`开盘涨停`）。可买提供 `buy`（开盘原价）、`amount`（当日成交额，元）。有实际持仓的须有 `buy_factor`、`sell_factor`、`sell`（实际原价）、`sell_day` 和 `adj_closes`（买入日起至卖出前一日的复权收盘，只有已核实停牌才写 `null`）。按原价算手数和成本，按 `sell × sell_factor / (buy × buy_factor)` 算复权盈亏。零手不等待该股退出，全批零手占到 D+1。
- `normal` 和 `stress` 是各自的逐批数组，`checked_dates` 下两组分别填独立复算方列出的 `[[信号日,占用末日],…]`。两档**不互相对齐**。每批填 `start,end,fee,confirmed,settled,start_equity,end_equity,lots,cost,gross_pnl,ret,nav,base,market`。`fee` 为 `0.003` 或 `0.007`，确认和结算均须为真；`lots` 按 picks 顺序逐股填整数手数。`cost` 为买入日一次扣除的往返费用，`gross_pnl` 是未扣费复权盈亏，金额单位元。`ret` 是小数，`nav` 从 D+1 至本档占用末日逐日填相对开批权益的净值。每段两档各从 20,000 元起算，独立接续本档权益。
- `base`、`market` 各为本档同信号日的四榜、随机对照，单项合并上述信号和批次字段（不再嵌套对照）。各自按同档费率复利，晚卖不推迟 A。无候选或未结算填 `null`，整段该对照缺失，不能拿交集代替。示例见测试 `dual`、`test_dual_controls_own_dates`，为合成数据。
- `timelines` 以百分点展示前后段双账户结果。前段截至 2023-12-20，后段至 2026-12-18，按信号日分段。普通档各至少 60/20 批、回撤 ≤10%、净收益和去顶均正、严格胜两对照；压力档只判各段复利严格为正，其余指标仅描述。裁决只覆盖历史账户，最多标记历史候选；**不能将历史后段、压力批次或旧配对接口用于独立和前向晋级**。

### 旧版共享手数 `shared`（不适用 S02 和第二轮）

该模式仅在两档持仓完全相同、压力成本等于净收益再减 `0.4 × filled_ratio` 个百分点时适用。不能混入独立账户。

1. `history`：带上封存的 `plan`。`mechanism_passed`、`counter_checked`、`criteria_met` 均须为 `true`，表示确认原假设、反证和原登记额外要求（含各历史分段）均过；`rows` 按计划顺序提交，可分次，不能跨登记日。未交齐时只记入 `history_pending`，即使已交 60 批也停留待历史验证。齐后一次性转入 `training` 并评估，不再追加。批次格式如下；净值按日相对本批初始资金，收益为**百分点**，`filled_ratio` 为成交资金比例。对照是同一信号日、相同交易口径的净收益。示例为字段说明，不是实测。

   ```json
   {"batch":"全局唯一批号","start":"信号日","end":"结算日","n":1,"confirmed":true,"settled":true,
    "net":1,"stress":0.6,"nav":[0.99,1.01],"filled_ratio":1,"market_day":"信号日","base_day":"信号日","market":0,"base":0,
    "terms":{"fee_pct":0.3,"stress_pct":0.7,"market":"同日主板随机","base":"同日四榜去重"}}
   ```

2. 晋级历史候选后、首个独立信号前，单独提交 `{"op":"implementation","version":"原版本","confirmed":true,"files":{"相对路径/选股.py":"源码字节 SHA-256"}}`。列全实际参与选股的 Python 源码并保留该版本原件。程序逐文件核对，`engine` 是整个路径到摘要映射的 `digest`，登记稿另记 `registration_sha256`。实现只封存一次，改实现须另立版本。每次信号、结算、审核及重放都会回读源码；脚本不执行选股代码，不能凭文件摘要证明外部实际运行了哪些文件。
3. `signal`：历史候选才能用 `stage: independent`，独立通过才用 `stage: forward`。提交 `engine`（复制该版本封存值）、`batch`、`start`（必须是本机北京时间当天、登记后且上一批已结束的已核实交易日）、`selection`（实际信号内容）。同一版本只能有一个未结算批次。`settle`：`row` 为上述批次，另须含封存的 `engine`、`stage`、`signal`（信号文件 SHA-256），可从 `attempts[].pending` 复制绑定字段。未先封存的补采一律不算。每阶段至少 20 个新批次，样本不交叉，最新前向批须单独过线。
4. 三阶段均由 `evo_governance.assess` 按逐日净值重算：最大回撤 ≤10%，往返 0.30% 及 0.70% 后均正，净收益严格胜两组对照，按批去掉最高盈利 5%（向上取整）仍正。满样本未过即淘汰。
5. `review`：仅原生 `本机登记`（当日事前留存）可按治理规则进入正式审核；外部导入不转换来源。`review` 对象须有 `trusted:true`、`passed` 布尔结论、`reviewer`（与负责人不同）、`reason`、`at`（当日）、`version`、`samples`（队列该版本最新证据摘要）。缺可信独立审核仅为前向通过待审核。正式通过也仅指离线研究，不启用、不授权。
