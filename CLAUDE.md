# 项目说明（给 agent）

动手前先读 [docs/RETROSPECTIVE.md](docs/RETROSPECTIVE.md)：用户是谁、之前错在哪、12-05 重建了什么、后续规则。用法见 README。

要点：
- 用户用真钱做沪深主板 1–3 天短线（首板、连板龙头、涨停后回调、放量突破，看资金），最痛的是盘后选股花时间。
- 唯一的交付物是 `复盘/最新.md`；三次计划任务（9:26、11:35、15:40/18:00）调用 `scripts/run.cmd`。
- 不要把涨停股当风险剔除；只覆盖主板、排除 ST；不承诺收益。体检显示名单没有明显好过随机，报告里不要把名单说成买入信号。
- 旧系统（打分模型、回测、资金日报、网页看板）已删除；12-05 按用户要求连本地数据和 git 标签也删了，用户只要新版本。用户明确要求前不要恢复。

命令：
- 测试：`python -m pytest`（pytest.ini 已关掉缓存插件）
- 运行：`PYTHONIOENCODING=utf-8 python -m ashare close|midday|auction|backfill|checkup`
- 本机环境变量里的代理会让东财报 ProxyError，`net.py` 默认先直连。
- 本机没有 pwsh，用 `powershell.exe`（5.1）；`.ps1` 要存成 UTF-8 BOM + CRLF。
