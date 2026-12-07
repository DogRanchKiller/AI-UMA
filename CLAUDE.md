# 项目说明（给 agent）

动手前先读 [docs/RETROSPECTIVE.md](docs/RETROSPECTIVE.md)：用户是谁、之前错在哪、12-05 重建了什么、后续规则。用法见 README。

要点：
- 用户用真钱做沪深主板 1–3 天短线（首板、连板龙头、涨停后回调、放量突破，看资金），最痛的是盘后选股花时间。
- 交付物是 `复盘/最新.html` 和同内容的 `复盘/最新.md`；三次计划任务（9:26、11:35、15:40/18:00）调用 `scripts/run.cmd`；退出码不为 0 时它调 `scripts/notify.ps1` 弹一条 Windows 通知（原因取 `data/status.json` 里这次写的 msg），退出码照旧。
- 网页是 Apple 风格 A 稿（12-07 用户选定，纯黑底、#1c1c1e 面板、分段控件式栏目；样式在 `web.CSS`）。12-08 用户要「苹果系统的风格」，选了跟随系统浅色 / 深色、手机底部标签栏：深色仍是默认，浅色在 `web.LIGHT_CSS` 里只覆盖颜色（#f2f2f7 底、白面板，文字和涨跌色都过 4.5:1）；栏目 ≤640px 是屏幕底部标签栏（`web.TABBAR_CSS`，图标在 `web.NAV_ICONS`，`PAGES` 加栏目要配图标，有测试管），641–1239 是顶上分段控件，≥1240 是带图标的侧栏；viz 画布的字色按 `INKS` 跟着换。新写的颜色用 CSS 变量，写死的色值要在 LIGHT_CSS 补浅色；手机上顶栏不能加 backdrop-filter（会让里面 fixed 的标签栏贴不到屏幕底）。iPhone 靠 `web.VIEWPORT` 的 viewport-fit=cover 加 env(safe-area-inset-*) 让开刘海和底部横条，只在 Edge 里模拟过。手机上名单一只一行，右边两项由 `web.MOBILE_MAIN` 定，格子上的 data-k / data-m / data-l 只给样式用。名单工具条的「复制代码」复制当前标签下符合筛选的 6 位代码，一行一个。
- 网页是 12-05 用户要的深色界面，不是旧看板：`ashare/web.py` 用标准库生成单个 HTML，不开服务、不联网、不加依赖。列定义和说明文字在 `report.py`，md 和网页共用。
- 例外：`复盘/盘中.html`（`ashare/live.py`，每次写 `最新.*` 时一起写出）由浏览器在交易时间自己取数，每分钟 6 个请求：东财分时资金 2 个（上证+深证成指减科创综指+创业板综得到主板）、东财涨停/炸板/跌停池 3 个、腾讯行情 1 个取全部名单股（三大指数 sh000001、sz399001、sz399006 并在这个请求里，只当大盘背景，不进名单和情绪）；另外 9:25:05 只取一次腾讯看集合竞价（9:25–9:30 名单表显示「竞价涨幅」「占昨日成交」），东财照旧 9:30:05 起。涨停炸板跌停家数的小走势图用页面内存里最近 45 分钟的取数，不存盘。页面按固定规则判断资金、情绪、名单和变化，只描述、不说买卖，盘中数据不存盘。东财会拦这台电脑（12-05 下午 ulist.np、clist、push2his、fflow 先后被断），别往这页加逐只或翻页的请求，也不要为了绕开拦截换域名或伪装请求。
- 栏目：复盘（最新.html）、盘中、历史（历史.html，含 `data/status.json` 的运行状态）、体检、规则（md 转的网页）、模拟（只在本机，见下），都在 `复盘/` 下，`web.nav` 生成栏目条。个股卡的日线来自 `ashare/trend.py`（只用本地日线）。
- 3D 视图（12-07 用户要的）：`ashare/viz.py` 用 canvas 2D 自己做透视，不加依赖。历史页「数据链路」（数据源 → 计划任务 → 结果，来自 status.json 和最近一天的 summary）、盘中页「数据链路」（三路取数和名单，由 `live.py` 的 `linksBox` 按取数结果改）、复盘和历史的涨停/炸板/跌停立体柱子。断了画红色虚线并闪，顶上一行报警；正常用蓝（红绿在这里是涨跌）。canvas 下面的逐项清单是普通文字，画不出来也能看。
- 线上版：`ashare/online.py` 把盘中页、用户密码加密的 data.json（名单、上一个交易日情绪、点评、pages_v）和 pages.json（其余四个栏目整页，先 gzip 再加密，手机要 iOS 16.4+）推到公开仓库 DogRanchKiller/ashare-live（本地副本 `data/site`，网址 https://dogranchkiller.github.io/ashare-live/）。用户同意 9:26、15:40、18:00 和写完点评时自动推送；只推这个仓库，不强推。线上页平时 5 分钟重取一次 data.json，周一到周五 9:25–9:35 每分钟一次；页面写出线上这一版几点更新（data.json 的 Last-Modified），交易日 9:40 以后还没有今天的新版就提示。AI-UMA 仍要用户每次明确授权才 commit / push。
- 点评：Camber 自动任务工作日 11:35、15:50 叫 agent 写，用 `python -m ashare note noon|close <UTF-8 文件>` 写进 `data/notes.json`。只描述盘面，不说买卖、不预测。收盘点评会记下写时看到的复盘数（`seen`），之后复盘重做、数变了，盘中页在这条点评上方标出来。
- 模拟账户 A1（12-07 用户要的，方案 `docs/模拟账户方案-2026-12-07.md`，实现以 `docs/模拟账户实现规格-2026-12-07.md` 为准）：本金 2 万，agent 每晚下隔夜单，`ashare/paper.py` 按日线保守结算，和 200 个随机替身、同票机械卖法、沪深 300 比，固定跑到第 120 个交易日。这是「只描述、不说买卖」的写明例外，只限这个模拟账户，结果只放 `复盘/模拟.html`；复盘、竞价、点评、盘中页不提模拟买了什么，名单排序不受影响。
  - 流程：工作日 18:20 Camber 自动任务叫受限子代 `paper-trader`（`.StanAgent/agents/paper-trader.md`，里面有本机路径，只在本机、不进库；它只能读 `data/paper/inputs/**`、写 `data/paper/drafts/*.json`，shell 只放行 `paper pack` 和 `paper order data/paper/drafts/*.json`）。`paper pack` 从 12-08 起只在 18 点封存当晚名单、复盘 md、题材和账户状态；`paper order` 检查规矩后锁单（19:00 截止，不能覆盖），马上推私库 ashare-data，回执记提交号，凭 GitHub Activity 页的推送时间证明单子在开盘前写好。close 之后跑 `paper.settle` 重算全部，写 `data/paper/ledger.json` 和模拟页；没有 account.json 时只写一页「还没开始」。
  - 12-08 改定（`docs/模拟账户变更规格-2026-12-08.md`，和另两份冲突时以它为准）：每晚草稿必填 `top5`，「前 5 榜」是唯一主检验（每只 1 万元开盘买、成交价下方 7% 止损、最多 3 天，减同晚名单平均；第 120 晚 Newey–West 滞后 5、单边 5%；缺榜记 0、覆盖不足 90% 或有待核不下结论）；账户终点名次只作描述。起始日是 `paper.START`，第一次 pack 或 START 18:00 后的 settle 写进 account.json（连同三份规格的 SHA-256），之后这三份文档改了也不会重登记。日历 = 本地日线 ∪ 沪深 300（`hs300.csv`）；核不清（缺口、资料包坏、信号日不在日历）时截断到最后核实日、写 `blocked`，pack 不再封存。pack 每轮重读日线并核对发布标记、日线修改时间和源文件摘要，不符重试 3 轮后跳过。
  - `data/paper` 里的 account.json、inputs/、orders/、rejects/ 不要手改。`paper._fingerprint` 列出的函数和常量（含 `board.LIMIT`、START、FEES、RANKING）在第一张单以后改了，模拟页会一直写「结算代码改过」；要改先问用户。
  - 模拟页只在本机栏目条（`web.LOCAL_PAGES`），线上版不放，放进线上 iframe 时用 `.embed .local` 藏。
- 题材：`ashare/themes.py` 每天盘后把同花顺涨停原因和最强 20 个概念存到 `data/themes/`（最早 2025-11-21），取不到不影响复盘。首板、连板表里的「涨停原因」「最靠前概念」只描述，不进排序。
- 规则实验 12-06 起用保守口径：每笔 0.3%；低吸挂单价 = 次日参考昨收 × 97%，最低价到挂单价 × 99.7%（穿价）才算买到，按整数分取整，回测、冻结账、触发价共用 `rules.dip_levels`。过线的叫「待验证」，现在 0 条，复盘和竞价写 `frozen.NO_PASS`。原三条冻结成观察对象：`data/frozen_rules.json`、`data/frozen_track.csv` 不要手改；12-07 起记样本外结果。评判标准 12-06 登记在 `evaluation`；12-07 追加登记（用户 12-07 让 agent 按建议定）：每条凑够 20 个配对日和 50 笔名单成交就不再收新信号，最长 200 个市场交易日，下界用 t 分布，由 `frozen.verdict` 判定。第一次记账时写出只写一次的 `data/frozen_impl.json`（追加登记和代码指纹），不要删、不要改。相似日、个股条件、题材分组只上规则页，不进排序和页面提示。
- 冻结指纹：`frozen._fingerprint` 按源码（含注释、文档串）给 frozen.py 里列出的 20 个函数算哈希（rules、patterns、recap.mood、board、frozen 自己的），也记了几个常量。改其中任何一个字，规则页观察对象一节就会一直写「冻结后这些计算改过」。改说明文字、加功能时别碰这些函数；确实要改计算，先问用户。已结算、未触发的行在信号日排到特征窗第 30 个交易日之前以后不再重算。
- 备份：盘后复盘成功和写完点评后，`ashare/backup.py` 把白名单数据推到私有仓库 DogRanchKiller/ashare-data（本地 `data/backup`，用户同意自动推送）；要有 `data/backup_enabled` 才做。不放 bars、raw、体检结果、site 和密钥，不强推。冷备份在 `E:\AI股市分析-冷备份`（起步数据 zip 和 bars.csv.gz，每周五 18:15 自动任务刷新，和项目在同一块硬盘上，见那里的 `说明.txt`）。
- 缺数：池子没取到是 None，页面写「没取到」、表里写「—」，不能当成 0 家；东财池子回包 rc≠0、data 为空或缺 tc 都算没取到。
- 不要把涨停股当风险剔除；只覆盖主板、排除 ST；不承诺收益。体检显示名单没有明显好过随机，报告里不要把名单说成买入信号。
- 旧系统（打分模型、回测、资金日报、网页看板）已删除；12-05 按用户要求连本地数据和 git 标签也删了，用户只要新版本。用户明确要求前不要恢复。

命令：
- 测试：`python -m pytest`（pytest.ini 已关掉缓存插件）
- 运行：`PYTHONIOENCODING=utf-8 python -m ashare close|midday|auction|backfill|checkup`；盘中页和线上版：`note noon|close <文件>`、`password`（用户自己运行，agent 看不到密码）、`live`（重出并补推）；模拟账户：`paper pack|order <文件>|settle`（输出是 UTF-8）。
- 本机环境变量里的代理会让东财报 ProxyError，`net.py` 默认先直连。
- 盘后、午间快照退回腾讯时，用新浪现价核对时段后补个股 `netamount`；口径不同于东财，只作同日个股比较，不算主板或行业合计，午间与收盘混源不拆分。
- 本机没有 pwsh，用 `powershell.exe`（5.1）；`.ps1` 要存成 UTF-8 BOM + CRLF。
- agent 的 shell 里 `python` 是 Camber 自带的 3.14，没有 pandas；测试和命令用本机的 Python 3.12，PowerShell 里写 `& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"`。
- Camber 自动任务开的子会话没有内置浏览器（12-07 实测），要看 `盘中.html` 的点评任务发到主会话。交易日 9:20–16:30 有自动任务，这段时间不同时开多个子代（网关并发有上限，12-06 撞过）。
