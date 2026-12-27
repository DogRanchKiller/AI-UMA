"""盘中页 复盘/盘中.html：浏览器打开时自己取数，按固定规则判断盘面，不开服务、不加依赖。

三样数据都由浏览器直接去取：交易时间东财的资金和池子每 2 分钟一次（5 个请求），腾讯的名单行情每分钟一次（1 个请求）；
午休、收盘以后、休市和切到别的标签页时不自动取；用户可点「现在刷新」手动取一次：
- 主板主力资金：东财分时资金接口，2 个请求。主板 = 上证 + 深证 − 科创板 − 创业板：「上证指数 + 深证成指」的
  分时资金就是沪深两市全部，「科创综指 + 创业板综」是要减掉的两块。12-04 收盘这样算出 -425.0 亿，那天盘后快照
  逐只加总是 -425.1 亿（沪 -179.2、深 -245.9）；复盘里的 -420 亿去掉了 139 只 ST（它们合计 -5.2 亿）。
- 涨停、炸板、跌停：东财涨停池（push2ex）的三个池子，各 1 个请求，不翻页。
- 名单股：腾讯行情，1 个请求取全部（11-27 的 318 只一次取到）。买一、卖一和前一次同股报价来自这批快照，
  只在页面内存里对比；腾讯没有个股主力资金。
9:25:05 集合竞价出结果后，名单股的行情先取一次（只有腾讯这 1 个请求，东财的 5 个照旧 9:30:05 开始）。
两市成交额和上一交易日同一分钟比：报价到 9:30 以后取一次腾讯指数的五日分时（上证、深成各 1 个请求），
每个交易日取到一次就不再取、只放内存；失败隔 5 分钟再试，一天最多 3 次。所以打开页面的那一分钟是 8 个请求。
东财会对本机断开个别接口（12-05 下午 ulist.np、clist、fflow 先后被断），所以不加逐只或翻页的请求。

判断只描述盘面正在发生什么，不说买卖。「变化」只和这次打开页面以来记在内存里的数比，关掉就没了。
名单、上一个交易日的复盘摘要和 agent 的点评由 Python 写进页面（page(data)，见 daily.live_data）；
线上版（online=True，放在 GitHub Pages）不带这些，打开后读同目录的 data.json，输密码在浏览器里解密（见 online.py）。
"""
from __future__ import annotations

import hashlib
import json
import re
from html import escape

from . import assets, board, recap, report, viz, web

TURN = 20   # 亿：资金从这一段的最高（最低）点回头超过这么多才算转向
FLAT = 5    # 亿：30 分钟进出不到这么多算基本没动
BACK = 10   # 分钟：「变化」和大约这么久以前的那一次比

CFG = {'main': [[p, lo, hi] for p, _, lo, hi in board.RANGES],
       'mood': {'strong': list(recap.MOOD_STRONG), 'weak': list(recap.MOOD_WEAK)},
       'turn': TURN, 'flat': FLAT, 'back': BACK, 'trig_note': report.TRIGGER_NOTE}
TOC = (('now', '现在的盘面'), ('comments', '点评'), ('flow', '主板主力资金'), ('pools', '涨停和炸板'),
       ('list', '名单股'), ('links', '数据链路'), ('notes', '说明'))
SHELL_SLOT = '@@shell@@'   # 线上页版本号的占位，page() 里换成摘要

NOTES = [
    '数据：主力资金来自东方财富的分时资金接口，涨停、炸板、跌停来自东财的涨停池，名单股的价格和买卖盘来自腾讯行情。'
    '交易时间资金和涨停池每 2 分钟取一次（东财 5 个请求），名单股行情每分钟取一次（腾讯 1 个请求）。'
    '午休、收盘以后、周末和切到别的标签页时不自动取；工作日 9:35 以后仍只给旧交易日数据的来源，暂停到下个工作日。'
    '哪一样取不到，最上面会写原因，并把那一样逐步放慢重试：东财最慢 30 分钟一次，腾讯最慢 10 分钟一次。'
    '非交易时间也可以按「现在刷新」手动取一次，按过以后 2 分钟内不能再按。',
    '9:25 集合竞价出结果以后，名单股的行情先取一次（只有腾讯 1 个请求，东财照旧 9:30 开始）；'
    '9:25–9:30 名单表里的涨跌是竞价涨幅，另有一列竞价成交占昨日成交。',
    '「现在的盘面」上面一行是上证、深成、创业板指和两市成交额，和名单股在同一个腾讯请求里取，不多发请求。'
    '两市成交额是上证指数加深证成指两行的成交额，含 ST 和创业板，不是复盘里的主板成交额，只当大盘背景看。'
    '9:30 以后另取一次腾讯的上一交易日分时成交额（2 个请求，每个交易日取到一次就不再取），'
    '和上一交易日同一分钟比；午休按 11:30 比，收盘以后是全天比全天。两市不在同一分钟、或上一交易日这一分钟没有数时不比。',
    '涨停和炸板下面的小图是这个页面打开以后每次取到的涨停、炸板、跌停家数，最多留 45 分钟，只在页面里、不存盘；'
    '切到后台或断网时中间没有数，线会断开，不补。',
    '只看沪深主板、去掉 ST。主力资金是两市的数减去科创板、创业板，这一项含 ST 股，复盘里的主力净额不含，'
    '所以收盘后两边会差几亿（12-04 这里 -425 亿，复盘 -420 亿）。资金图下面的「两市主力」含创业板、科创板，'
    '用来和别处看到的两市数对照。',
    '主力 = 超大单 + 大单，是东财按每笔成交的金额分的，不等于机构。主力、中单、小单加起来约等于 0：'
    '主力净卖出多少，中小单就净买入多少。',
    f'资金怎么判断：从这一段的最高（最低）点回头超过 {TURN} 亿才算转向；30 分钟进出不到 {FLAT} 亿算基本没动；'
    '最近 30 分钟是之前平均速度的 1.5 倍以上算加快，不到一半算放慢。',
    f'情绪和复盘用同一条规则，只是换成盘中到现在的数：昨天涨停的股今天平均涨 {recap.MOOD_STRONG[0]}% 以上、'
    f'且炸板率不超过 {recap.MOOD_STRONG[1]:.0%} 算偏强；平均涨跌低于 {recap.MOOD_WEAK[0]}%、或炸板率 '
    f'{recap.MOOD_WEAK[1]:.0%} 以上算偏弱；其余算一般。炸板率 = 炸板 ÷（涨停 + 炸板）。'
    '「昨天涨停的」就是名单里的连板和首板，名单不是上一个交易日选的、或者腾讯给到今天行情的不到九成时不算。'
    '平均涨跌按 0.01%、炸板率按 0.1% 舍入后再比，和复盘一样。',
    '名单股：现价在涨停价、卖盘是空的算封住；今天碰过涨停价、现在没封住算炸开；封单金额 = 涨停价上的买一手数 × 100 × 买一价。'
    '量比 = 今天每分钟的成交量 ÷ 过去 5 天每分钟的平均量。',
    '盘口快照：腾讯报价时间和页面取到时间都是北京时间。只列买一、卖一，价差是卖一价减买一价。'
    '同一只股票、同一连续交易时段，连续两次取到的报价时间递增，报价间隔、取数间隔和报价延迟都在 90 秒以内才比。'
    '同价才比挂单手数，区间成交是两次累计成交之差；快照看不出挂单变化的原因。',
    f'「变化」只和这次打开页面以来记下的数比（大约 {BACK} 分钟前的那一次；页面开着不到 {BACK} 分钟，'
    '就和刚打开时比），只在内存里，关掉页面就没了。',
    '点评是 agent 在午休和收盘后各看一次写的，只描述盘面，不是买卖建议。',
    '盘中的这些数没有历史数据可以检验，不知道照着它买卖会不会更好。这里只描述盘面，不是买卖信号。',
    '接口都是东财、腾讯网页自己用的，没有公开文档，随时可能改；请求太频繁也可能被暂时拦住。',
]
ONLINE_NOTES = [
    '名单、点评和其余栏目是电脑推到网站上的：页面平时 5 分钟看一次网站上有没有新的一版，9:25–9:35 每分钟看一次（电脑 9:26 推竞价后的一版）。'
    '页面顶上写着线上这一版几点更新；交易日 9:40 以后还没有今天的新版，最上面会提示，但这一页看不出电脑那边为什么没推。',
    '页面本身的代码更新以后，开着的页面会自己重新载入一次换成新版，不用再输密码：开盘前、午休、收盘以后马上换；'
    '交易时间（9:25–15:00）里正开着看的不打断，等午休、收盘，或者下次刚打开、刚切回这一页时再换。'
    '重新载入以后，这一页内存里记下的涨停走势和「变化」对比从头记。',
]

WATCH = """<section id="watch" aria-labelledby="watch-title">
<h2 id="watch-title">盘中变化<small id="watch-note"></small></h2>
<div class="panel watch-panel">
<a class="btn" href="盘中跟踪.html">全主板条件跟踪与回看</a>
<a class="btn" href="消息中心.html">消息中心</a>
<p id="watch-state" role="status"></p>
<ul id="watch-events"></ul>
<button type="button" class="btn" id="watch-more" aria-controls="watch-events" hidden></button>
<div class="watch-tools"><details id="watch-list"><summary id="watch-count"></summary><div id="watch-stocks"></div>
<button type="button" class="btn" id="watch-clear" hidden>清空后台自选</button></details>
<button type="button" class="btn" id="watch-send" aria-describedby="watch-receipt">交给本机后台</button></div>
<p id="watch-receipt" role="status"></p><div class="plan-review" id="watch-plans" hidden></div></div></section>
"""

HEADER = ('<header class="top"><div><h1 id="brief-title">每日简报</h1></div><p class="meta">{meta}</p></header>\n')

GATE = """<div id="opening" role="status"><span id="opening-text">正在打开简报…</span>
<button type="button" class="btn" id="opening-retry" hidden>重新连接</button></div>
<form id="gate" class="panel gate" hidden>
<svg class="gate-icon" width="56" height="56" viewBox="0 0 56 56" aria-hidden="true"><rect width="56" height="56" rx="14" fill="currentColor"/>
<path d="M12 37 23 25 31 31 44 16 M33 16H44V27" fill="none" stroke="var(--on-pri)" stroke-linecap="round" stroke-linejoin="round" stroke-width="3.5"/></svg>
<h2>沪深主板</h2><p class="muted">解锁后查看每日简报、行情与复盘</p>
<label for="pw" class="sr">访问密码</label><div class="gate-row"><input id="pw" type="password" placeholder="访问密码" autocomplete="current-password" required>
<button type="submit" id="pw-go" class="btn">打开简报</button></div><p id="gate-msg" class="gate-msg" role="alert"></p>
<small>这台设备会记住密码，回访时可先看已保存的简报。</small></form>
"""

BODY = """<div id="status" class="status idle"><span class="dot" aria-hidden="true"></span><span id="status-text">正在取数…</span>
<span id="status-at" class="at"></span><button type="button" id="refresh" class="btn">现在刷新</button><ul id="status-errs" hidden></ul></div>
<section id="brief" aria-label="每日简报" hidden>
<div class="brief-overview"><div id="breadth" class="panel" hidden></div>
<p id="brief-lead"></p><div id="brief-alert" role="status"></div>
<section id="brief-changes" aria-label="每日变化" hidden></section></div>
<details id="mine" class="panel"><summary id="mine-title">我的股票</summary><div id="mine-list"></div>
<p class="note">仅本设备。逐股范围表示开页时的报价范围，后台采样以实际记录为准。</p></details>
<details id="brief-diff" class="panel brief-detail"><summary id="diff-title">四榜变化</summary><div id="diff-list"></div></details>
<details class="panel brief-detail" id="brief-funds"><summary id="funds-title">四榜资金</summary><div id="funds-list"></div></details>
<details class="panel brief-detail" id="brief-replay"><summary id="replay-title">事件回放</summary>
<div id="replay-local"></div><div id="replay-close"></div></details>
<div class="sector-list"><h2>行业观察</h2>
<div class="brief-tabs" role="group" aria-label="观察方向">
<button type="button" data-kind="short" aria-pressed="true">短线强势</button>
<button type="button" data-kind="pull" aria-pressed="false">回调突破</button>
<button type="button" data-kind="trend" aria-pressed="false">趋势波段</button>
<button type="button" data-kind="value" aria-pressed="false">中长期价值</button></div>
<p id="brief-count"></p><div id="brief-value" hidden></div><div class="panel" id="brief-groups"></div>
<button type="button" id="brief-more" aria-expanded="false" aria-controls="brief-groups" hidden></button>
<p id="brief-rule"></p></div></section>
<noscript><p class="warn">这个页面要在浏览器里开着 JavaScript 才能取数。</p></noscript>
<section id="now"><h2><span id="now-title">现在的盘面</span><small>只描述盘面，不是买卖信号</small></h2>
<div id="idx" class="panel idx" hidden></div><dl id="judge" class="panel judge"></dl></section>
<section id="comments" hidden><h2>盘面点评</h2>
<div id="comments-body" class="panel pad comments"></div></section>
<section id="flow"><h2>主板主力资金<small id="flow-note"></small></h2><div class="panel box">
<div id="kpis" class="lv-kpis"></div>
<div class="plot"><p id="tip" class="tip"></p><div id="chart" class="chart"></div></div>
<ul id="parts" class="parts"></ul></div></section>
<section id="pools"><h2>涨停和炸板<small id="pool-note"></small></h2><div class="panel box">
<div id="pool-kpis" class="lv-kpis"></div><div id="pool-trend" class="pool-trend" hidden></div><div id="pool-lines" class="pool-lines"></div></div></section>
<section id="list"><h2>名单股<small id="list-note"></small></h2><div id="list-body"></div></section>
<dialog class="card book" id="book" aria-labelledby="book-title"><div class="card-in">
<div class="card-top"><h2 id="book-title"></h2><button type="button" class="x" id="book-close" aria-label="关闭盘口快照" title="关闭">×</button></div>
<div id="book-body"></div></div></dialog>
{links}
"""


VIEW = """<main id="twilight" hidden></main>
<div id="view" class="view" hidden><iframe id="view-f" title="栏目内容"></iframe>
<p id="view-msg" class="view-msg" role="status"></p></div>
"""


def page(data: dict | None = None, online: bool = False, *, research=False) -> str:
    """data：名单、复盘摘要、点评（见 daily.live_data）。online：线上版，不带 data，打开后输密码解密 data.json；
    其余栏目点开时按加密索引取对应密文，同一把密钥解开后放进 iframe。"""
    notes = ''.join(f'<li>{escape(n)}</li>' for n in NOTES + (ONLINE_NOTES if online else []))
    meta = '<span id="made"></span>'
    links = ('<section id="links"><h2>数据链路<small>这一页从哪里取数，哪一环断了标红</small></h2>'
             + viz.block('links-3d', viz.live_links(online), '盘中页的数据链路：三路行情和电脑端名单，断了的标红',
                         live=True) + '</section>')
    # 数据里的 < 全部转义，名称或点评里有 </script> 也不会提前结束脚本
    embed = '' if online else ('<script type="application/json" id="page-data">'
                               + json.dumps(data, ensure_ascii=False).replace('<', '\\u003c') + '</script>\n')
    cfg = {**CFG, 'online': online, **({'shell': SHELL_SLOT} if online else {})}
    toc = TOC if online else (TOC[0], ('watch', '盘中变化'), *TOC[1:])
    toc = (('brief', '行业观察'), *toc)
    body = BODY.replace('{links}', links)
    sync = ('<div id="sync" hidden><span id="sync-state" role="status"></span>'
            '<button id="sync-retry" type="button" class="btn" hidden>重试</button></div>'
            '<p id="brief-sync" role="status" hidden><span></span> '
            '<button id="brief-retry" type="button" class="btn" hidden>重试</button></p>' if online else '')
    if not online:
        body = body.replace('<section id="comments"', WATCH + '<section id="comments"')
        if research:
            body = body.replace('<section id="brief"', web.RESEARCH_LINK + '<section id="brief"')
    html = ('<!doctype html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
            f'{web.VIEWPORT}\n'
            + ('<meta name="robots" content="noindex">\n' if online else '') +
            f'<title>盘中</title>\n<style>{web.CSS}{viz.CSS}{CSS}{TWILIGHT_CSS if online else PLAN_CSS}</style>\n</head>\n<body>\n{web.nav("盘中", online, toc)}'
            f'<main class="wrap" id="main">\n'
            f'{HEADER.format(meta=meta)}{GATE if online else ""}<div id="app"{" hidden" if online else ""}>\n{sync}{body}'
            f'<footer id="notes"><h2>说明</h2><ul>{notes}</ul></footer>\n</div>\n</main>\n{VIEW if online else ""}'
            f'{embed}<script>{web.NAV_SCRIPT}</script>\n<script>{web.A11Y_SCRIPT}</script>\n{viz.tag()}'
            f'<script>const CFG = {json.dumps(cfg)};\n{SCRIPT if online else LOCAL_SCRIPT}</script>\n</body>\n</html>\n')
    if not online:
        return html
    # 版本号是页面其余内容的摘要，代码不变它就不变。online.site_files 把同一个号放进 data.json，
    # 开着的旧页面看到对不上，就自己重新载入换成新版（live-boot.js 的 upgrade）
    return html.replace(SHELL_SLOT, hashlib.sha256(html.encode('utf-8')).hexdigest()[:12], 1)


def shell(html: str) -> str:
    """线上页（page(online=True)）自带的版本号；找不到时是空串，开着的页面就不会自己换新，推送照常。"""
    found = re.search(r'"shell": "([0-9a-f]{12})"', html)
    return found[1] if found else ''


# —— 页面脚本，分四段：取数、判断、显示、解密和启动 ——

SCRIPT_FETCH = assets.text('live-fetch.js')

SCRIPT_JUDGE = assets.text('live-judge.js')

SCRIPT_VIEW = ''.join(assets.text(name + '.js') + '\n' for name in
                      ('live-view', 'daily-change', 'brief-changes', 'journal-core', 'personal-stocks', 'plan-review', 'brief-review', 'live-brief'))

SCRIPT_BOOT = assets.text('live-boot.js')

SCRIPT = (SCRIPT_FETCH + SCRIPT_JUDGE + SCRIPT_VIEW + assets.text('scout-account.js')
          + assets.text('twilight.js') + SCRIPT_BOOT)
LOCAL_SCRIPT = (SCRIPT_FETCH + SCRIPT_JUDGE + SCRIPT_VIEW
                + assets.text('watch-change.js') + assets.text('live-watch.js') + SCRIPT_BOOT)

CSS = assets.text('live.css')
TWILIGHT_CSS = assets.text('twilight.css')
PLAN_CSS = assets.text('plan-review.css')
