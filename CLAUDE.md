# 项目说明（给 agent）

动手前先读 [docs/RETROSPECTIVE.md](docs/RETROSPECTIVE.md)：用户是谁、之前错在哪、12-05 重建了什么、后续规则。用法见 README。

要点：
- 用户用真钱做沪深主板 1–3 天短线（首板、连板龙头、涨停后回调、放量突破，看资金），最痛的是盘后选股花时间。
- 交付物是 `复盘/最新.html` 和同内容的 `复盘/最新.md`；三次计划任务（9:26、11:35、15:40/18:00）调用 `scripts/run.cmd`。
- 网页是 12-05 用户要的深色界面，不是旧看板：`ashare/web.py` 用标准库生成单个 HTML，不开服务、不联网、不加依赖。列定义和说明文字在 `report.py`，md 和网页共用。
- 例外：`复盘/盘中.html`（`ashare/live.py`，每次写 `最新.*` 时一起写出）由浏览器在交易时间自己取数，每分钟 6 个请求：东财分时资金 2 个（上证+深证成指减科创综指+创业板综得到主板）、东财涨停/炸板/跌停池 3 个、腾讯行情 1 个取全部名单股。页面按固定规则判断资金、情绪、名单和变化，只描述、不说买卖，盘中数据不存盘。东财会拦这台电脑（12-05 下午 ulist.np、clist、push2his、fflow 先后被断），别往这页加逐只或翻页的请求，也不要为了绕开拦截换域名或伪装请求。
- 栏目：复盘（最新.html）、盘中、历史（历史.html，含 `data/status.json` 的运行状态）、体检、规则（md 转的网页），都在 `复盘/` 下，`web.nav` 生成栏目条。个股卡的日线来自 `ashare/trend.py`（只用本地日线）。
- 线上版：`ashare/online.py` 把盘中页、用户密码加密的 data.json（名单、上一个交易日情绪、点评、pages_v）和 pages.json（其余四个栏目整页）推到公开仓库 DogRanchKiller/ashare-live（本地副本 `data/site`，网址 https://dogranchkiller.github.io/ashare-live/）。用户同意 9:26、15:40、18:00 和写完点评时自动推送；只推这个仓库，不强推。AI-UMA 仍要用户每次明确授权才 commit / push。
- 点评：Camber 自动任务工作日 11:35、15:50 叫 agent 写，用 `python -m ashare note noon|close <UTF-8 文件>` 写进 `data/notes.json`。只描述盘面，不说买卖、不预测。
- 不要把涨停股当风险剔除；只覆盖主板、排除 ST；不承诺收益。体检显示名单没有明显好过随机，报告里不要把名单说成买入信号。
- 旧系统（打分模型、回测、资金日报、网页看板）已删除；12-05 按用户要求连本地数据和 git 标签也删了，用户只要新版本。用户明确要求前不要恢复。

命令：
- 测试：`python -m pytest`（pytest.ini 已关掉缓存插件）
- 运行：`PYTHONIOENCODING=utf-8 python -m ashare close|midday|auction|backfill|checkup`；盘中页和线上版：`note noon|close <文件>`、`password`（用户自己运行，agent 看不到密码）、`live`（重出并补推）。
- 本机环境变量里的代理会让东财报 ProxyError，`net.py` 默认先直连。
- 本机没有 pwsh，用 `powershell.exe`（5.1）；`.ps1` 要存成 UTF-8 BOM + CRLF。
