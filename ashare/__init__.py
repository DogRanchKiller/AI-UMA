"""沪深主板短线盘后复盘工具。用法见 README.md，命令入口见 __main__.py。

    net       取数（先直连，失败走系统代理）
    sources   东方财富 / 腾讯行情接口
    board     主板代码范围、涨停价
    bars      本地日线库 data/bars.csv.gz
    patterns  四种买点和卖出规则
    recap     一天的情绪摘要和名单
    track     名单记账与事后表现
    report    生成 Markdown
    daily     close / midday / auction / backfill
    checkup   历史体检
    rules     规则实验（买法 × 卖法 × 情况）
"""
