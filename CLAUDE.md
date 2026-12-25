# 项目说明（给 agent）

动手前先读 [docs/RETROSPECTIVE.md](docs/RETROSPECTIVE.md)：用户是谁、之前错在哪、12-05 重建了什么、后续规则。用法见 README；每个模块和资源文件管什么、细节、改完跑哪些测试见 [docs/模块.md](docs/模块.md)。

Camber 会话用量：
- 合并能一起做的检查。长日志、行情表和测试结果在本机筛选，只返回结论、失败项和文件位置。清单只在状态变化时更新一次。
- 多阶段任务到能独立验收的节点，主会话收齐本阶段子代结果，在 `docs/handoff/` 写短交接，列明用户已授权的范围、已验证结果、相关路径、下一阶段目标和验收条件。还有已授权的下一阶段时，直接运行 `python scripts/camber_next_phase.py "交接文件路径" "下一阶段目标"`。拿到新会话编号后旧会话收尾。回执不明时用同一路径和目标重试。
- 完成任务或等用户决定就停。日常定时任务和受限子代按原流程收尾。接班会话按交接路径读必要文件。

要点：
- 用户用真钱做沪深主板 1–3 天短线（首板、连板龙头、涨停后回调、放量突破，看资金），最痛的是盘后选股花时间。
- 交付物是 `复盘/最新.html` 和同内容的 `复盘/最新.md`；计划任务调 `scripts/run.cmd`（固定用 Python312），出错弹 Windows 通知。
- 网页不是旧看板：`ashare/web.py`（历史页、体检和规则页、模拟页分别在 `web_history.py`、`web_doc.py`、`web_paper.py`）用标准库生成单个 HTML，不开服务、不联网、不加依赖。列定义和说明文字在 `report.py`，md 和网页共用。
- 页面是用户选定的 Apple 风格，跟随系统深浅色：手机和平板是 iOS 的样子，电脑上（用鼠标或触控板）是 macOS 的样子（`site-mac.css`），宽 ≥800px 就有左边栏，线上版和本机一样。CSS 和 JS 在 `ashare/assets/`，改样式改那里。红涨绿跌，数据链路里正常用蓝；新颜色用 CSS 变量，写死的色值在 `site-light.css` 补浅色；手机顶栏不加 backdrop-filter；`PAGES` 加栏目要配图标。
- 例外：`复盘/盘中.html`（`ashare/live.py`）由浏览器在交易时间自己取数，只描述、不说买卖；东财资金 2 个、池子 3 个请求每 2 分钟一次，腾讯 1 个每分钟一次（12-08 用户定），另外每个交易日 2 个腾讯分时。东财会拦这台电脑：别加逐只或翻页的请求，不换域名、不伪装绕拦截；程序里东财请求至少隔 1 秒、同一接口一次运行里试满还不通就不再打（`net.py`），别改快。
- agent 排查东财：先看 `data/run.log`、`data/status.json` 和浏览器的网络记录；真要发请求，每个接口最多 1 次，不写循环、不翻页、不连着换接口试。跑测试不会打东财（12-08 拦住外网跑全套核对过）。
- 线上版：程序自动推公开仓库 DogRanchKiller/ashare-live（用户同意），只推这个仓库、不强推；网页密码 agent 看不到。AI-UMA 每次 commit / push 都要用户明确授权。
- 点评：只描述盘面，不说买卖、不预测，用 `note` 写。
- 模拟账户 A1（`ashare/paper.py`）是「只描述、不说买卖」的写明例外，只限模拟页：结果只放 `复盘/模拟.html`（12-08 用户定线上版也放，和其他栏目一样加密；方案第 7 节「线上版不放」那句不再适用，规格文档不改）；复盘、竞价、点评、盘中页不提模拟买了什么，名单排序不受影响。`data/paper` 里的 account.json、inputs/、orders/、rejects/ 不要手改；`paper._fingerprint` 列的函数和常量改了要先问用户；三份规格（列在 `docs/模块.md` 的 paper.py 节）不挪不改。
- 复盘页「分析所选」面板（`ashare/advice.py`、`assets/advice.js`，12-11 用户定）是第二个写明例外：只在这个面板里、只对用户勾选或标了已持有的票，按用户 12-04 的买卖规则写建仓 / 减仓倾向，并注明体检结果；名单排序、点评、竞价、盘中页照旧只描述。
- 每日精选页（`ashare/daily_picks.py`，12-24 用户要求 AI 每天推荐股票）是第三个写明例外：只在 `复盘/每日精选.html` 写选股、理由和放弃条件，注明未经验证，封存后不改；用户当天同意线上版也放，和其他栏目一样加密；名单排序、点评、竞价、盘中页不提。
- 题材：涨停原因、概念只描述，不进排序。
- 规则实验：`data/frozen_rules.json`、`data/frozen_track.csv`、`data/frozen_impl.json` 不要手改；相似日、个股条件、题材分组只上规则页，不进排序和页面提示。
- 冻结指纹：`frozen._fingerprint` 按源码（含注释、文档串）给列出的 20 个函数和几个常量算哈希，改其中一个字，规则页就一直写「冻结后这些计算改过」。改说明文字、加功能时别碰这些函数；要改计算先问用户。
- 备份：`ashare/backup.py` 自动推私库 DogRanchKiller/ashare-data（用户同意），只推白名单，不放 bars、raw、体检结果、site 和密钥，不强推。
- 缺数：池子没取到是 None，页面写「没取到」、表里写「—」，不能当成 0 家；东财池子回包 rc≠0、data 为空或缺 tc 都算没取到。
- 不要把涨停股当风险剔除；只覆盖主板、排除 ST；不承诺收益。体检显示名单没有明显好过随机，报告里不要把名单说成买入信号。
- 旧系统（打分模型、回测、资金日报、网页看板）已删除，用户明确要求前不要恢复。
- 项目记忆独立：本项目的事实、进度、授权、故障和操作经验只存入 `fact_store` 的 `project` 范围，不存入 `practice` 或 `global`。仅使用本项目的记忆和交接，忽略其他项目的补充召回。判断当前故障要核对本次日志。

命令：
- 测试：`python -m pytest`（pytest.ini 已关掉缓存插件）
- 运行：`PYTHONIOENCODING=utf-8 python -m ashare close|midday|auction|backfill|checkup`；盘中页和线上版：`note noon|close <文件>`、`password`（用户自己运行，agent 看不到密码）、`live`（重出并补推）；模拟账户：`paper pack|order <文件>|settle`（输出是 UTF-8）。
- 本机环境变量里的代理会让东财报 ProxyError，`net.py` 默认先直连。
- 本机没有 pwsh，用 `powershell.exe`（5.1）；`.ps1` 要存成 UTF-8 BOM + CRLF。
- agent 的 shell 里 `python` 是 Camber 自带的 3.14，没有 pandas；测试和命令用本机的 Python 3.12，PowerShell 里写 `& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"`。
- Camber 自动任务开的子会话没有内置浏览器（12-07 实测），要看 `盘中.html` 的点评任务发到主会话。交易日 9:20–16:30 有自动任务，这段时间不同时开多个子代（网关并发有上限，12-06 撞过）。
