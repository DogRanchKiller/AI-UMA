"""可独立打开的样例时间线，展示重算结果，不接受实际交易输入。"""
from html import escape
import gzip
import hashlib
import json
import os

from .assets import text


def _trial(payload):
    from . import online
    salt = os.urandom(16)
    iterations = 200000
    key = hashlib.pbkdf2_hmac('sha256', b'1217', salt, iterations)
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
    box = dict(online.seal(key, gzip.compress(raw, mtime=0)), salt=online._b64(salt), iter=iterations, z='gzip')
    crypto, marker, _ = text('live-boot.js').partition('function savedKey()')
    if not marker:
        raise ValueError('需核对解锁脚本')
    return f'{crypto}\nconst trialBox={json.dumps(box)};'


def opening(payload):
    codes = dict.fromkeys(code for group in payload.get('groups', {}).values() for code in group)
    rows = [payload['summary'][code] for code in codes]
    moves = [row[2] for row in rows if row[2] is not None]
    up, down = sum(p > 0 for p in moves), sum(p < 0 for p in moves)
    day = escape(payload.get('marketDay') or '日期待核')
    counts = (f'<b class="up">上涨 {up}</b><span>平 {len(moves)-up-down}</span><b class="down">下跌 {down}</b>'
              if moves else '涨跌待核')
    missing = f' · {len(rows)-len(moves)} 只待核' if moves and len(moves)<len(rows) else ''
    return (f'<section class="ws-first ws-head"><strong>简报名单 · {day} 收盘</strong>'
            f'<span>{len(rows)} 只{missing}</span><div class="ws-head">{counts}</div></section>')


def _first_stocks(payload):
    stocks = []
    for code, (name, _, pct, *_) in list(payload['summary'].items())[:6]:
        change = '待核' if pct is None else f'{pct:+.2f}%'
        tone = '' if not pct else 'up' if pct>0 else 'down'
        stocks.append(f'<button class="ws-panel" data-desk="find" value="{escape(code)}">'
                      f'<span>{escape(name)}<small>{escape(code[2:])}</small></span><b class="{tone}">{change}</b></button>')
    return '<div class="ws-opening">'+''.join(stocks)+'</div>'


def dashboard(payload, *, assets=None):
    """独立登录的工作台直出收盘概况，离线样例仍用试用码。"""
    if not payload['cards'] or any(c['account'] != 'sample-office' for c in payload['cards']):
        raise ValueError('仅限办公室样例')
    css = '\n'.join(text(f) for f in ('site.css','site-light.css','site-mac.css','wealth-desk.css'))
    tabs = [('home','首页','M3 10L12 3L21 10V21H15V14H9V21H3Z'),
            ('market','市场','M3 19H21M5 15L10 9L14 12L21 4M16 4H21V9'),
            ('ask','AI 助手','M3 4H21V17H12L6 21V17H3ZM8 9H16M8 12H13'),
            ('invest','投资','M3 6H21V20H3ZM7 6V3H17V6M3 12H21M11 11V14H13V11'),
            ('more','更多','M4 5H20V19H4ZM8 12H9M12 12H13M16 12H17')]
    own = payload.get('personalBook')
    if own:
        icons = {key: path for key, _, path in tabs}
        tabs = [('home','今天',icons['home']), ('book','持仓',icons['invest']), ('market','机会',icons['market']),
                ('results','成绩','M3 21H21M6 17V11M12 17V4M18 17V8')]
    nav = ''.join(f'<a href="#{key}"><svg aria-hidden="true" viewBox="0 0 24 24"><path d="{path}"/></svg>{name}</a>'
                  for key, name, path in tabs)
    assistant = '\n'.join(text(f) for f in ('wealth-assistant.js','wealth-media.js')) if 'media' in payload else ''
    if payload.get('ledger'):
        assistant += '\n'+text('wealth-book.js')
    if own:
        css += '\n'+text('wealth-workspace.css')
        assistant += '\n'+text('wealth-own.js')+'\n'+text('wealth-workspace.js')
    if payload.get('budgets') and payload.get('ledger'):
        assistant += '\n'+text('wealth-exception.js')
    script = text('wealth-desk.js')+'\n'+assistant
    push = ('<link rel="manifest" href="/wealth-push.webmanifest" crossorigin="use-credentials">'
            '<script src="/wealth-push.js" defer></script>') if payload.get('pushKey') else ''
    hide = ' hidden' if own else ''
    direct = assets is not None and payload.get('privateGate') and own and payload.get('marketOnly')
    lock = '<button id="lock">退出</button>' if direct else '<button id="lock">锁定</button>'
    if direct:
        gate = ''
        overview = opening(payload)
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':')).replace('<', r'\u003c')
        script += "\nopenDesk(JSON.parse(byId('desk-data').textContent));"
        assets['/desk.js'] = (script.encode(), 'text/javascript; charset=utf-8')
        boot = f'<script type="application/json" id="desk-data">{raw}</script><script src="/desk.js" defer></script>'
    else:
        overview = ''
        gate = f'''<form id="gate"><h1>财富助手</h1><p{hide}>离线试用 · 虚构账户</p>
<label for="pin"{hide}>输入公开试用码 1217</label><input id="pin" required inputmode="numeric" maxlength="4" autocomplete="off"{hide}>
<button class="primary">{'打开' if own else '解锁样例'}</button><p role="status" id="hint"></p></form>'''
        if payload.get('privateGate'):
            script += "\nbyId('pin').value='1217';byId('gate').requestSubmit();"
        boot = f'<script>{_trial(payload)}\n{script}</script>'
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<link rel="icon" href="data:,"><title>财富助手{'' if own else ' · 离线试用'}</title>{push}<style>{css}</style>
<body class="{'' if direct else 'locked'}{' workspace' if own else ''}">{gate}
<div id="app"{'' if direct else ' hidden'}><nav class="site" aria-label="主导航"><div class="site-in"><strong>财富助手</strong><div class="views">{nav}</div></div></nav>
<main><header><h1 tabindex="-1" id="title">{'今天' if direct else ''}</h1><button id="mask">隐藏金额</button><a href="#messages">消息</a>{'<a href="#ask">AI 助手</a><a href="#more">管理</a>' if own else lock}</header>
<div id="caption"></div><div id="close-summary">{overview}</div>
{'<form id="stock-search" role="search"><input type="search" aria-label="搜索股票" placeholder="搜索股票名称或代码" autocomplete="off"><button>搜索</button><div id="stock-matches" role="status"></div></form>' if own else ''}
<div role="status" id="status"></div><div id="content">{_first_stocks(payload) if direct else ''}</div>
<footer><button id="chat"{hide}>问问 AI</button><span>{'行情只读' if direct else '个人账本' if own else '本机样例 · 仅供演练'}</span>{lock if own else ''}</footer></main>
<dialog aria-labelledby="subject"><header><h2 id="subject"></h2><button id="close">返回</button></header><div id="sheet"></div></dialog></div>
{boot}</body></html>'''


def page(cards, d1):
    def money(n):
        return '待核' if n is None else f'¥{n/100:,.2f}'

    options, panels = [], []
    for i, c in enumerate(cards):
        time = c['at'][11:16]
        symbol = escape(c['code'])
        label = escape(c['label'])
        options.append(f'<option value="{i}">{time}　{label}</option>')
        price = '待核' if c['price'] is None else f'{c["price"]/1000:.2f} 元'
        size = (f'{c["qty"]} 股 · 含费 {money(c["net"])} · 完成后仓位 {c["weight"]:.1%}'
                if c['qty'] else '本次无新增数量')
        stress = ''.join(f'<p>{title}　{money(c["before"][k])} → {money(c["after"][k])}</p>'
                         for k, title in [('planned','计划损失'), ('index','指数下跌 6%'), ('industry','行业共跌 10%'),
                                          ('gap','跳空 12%'), ('locked','无法卖出跌 19%')] if 'before' in c)
        until = f' · {c["until"][11:16]} 前有效' if c['qty'] else ''
        panels.append(f'''<article {"hidden" if i else ""}>
<div class="totals"><div>总资产<strong>{money(c['equity'])}</strong></div><div>可用现金<strong>{money(c['available'])}</strong></div><div>委托占用<strong>{money(c['reserved'])}</strong></div></div>
<h2>{time}　{label}<small>第 {c['version']} 版 · 样例回放</small></h2>
<p class="task">{escape(c['reason'])}。{escape(c['check'])} 复查。</p>
<h3>{escape(c['action'])} · {symbol}{until}</h3><p>{size}</p>
<p>报价 {price} · 计划区间 {c['low']/1000:.2f}–{c['high']/1000:.2f} 元</p>
<h3>持仓与委托</h3><p>{symbol}　{c['positions'].get(c['code'],0)} 股 · 可卖 {c['sellable'].get(c['code'],0)} 股 · 余单 {c.get('remaining',0)} 股</p>
<p>{escape(c['note'])} · {c['reconciliation']}</p>
<details><summary>查看依据和压力损失</summary><p>机械行业样例，突破后回踩区间。跌破 9.50 元或越界即停止。放量未能延续时保留现金。</p>
<p>行动前 → 假设完成后</p>{stress or '估值待核'}<p>模拟单股上限 20%，行业 30%，组合计划损失 3%。买卖各最低 5 元，卖出另计万分之五，滑点千分之一。</p></details></article>''')
    css = '\n'.join(text(f) for f in ('site.css','site-light.css','wealth.css'))
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>今日计划 · 离线试用</title><style>{css}</style><main class="wrap trial">
<header class="top"><h1>今日计划</h1><span>{cards[0]['day']} · 模拟账户</span></header>
<div class="steps"><select aria-label="选择复评时点">{''.join(options)}</select><button class="more pri" id="next">下一步</button></div>
<div aria-live="polite">{''.join(panels)}</div>
<details><summary>D1 为什么没有新增？</summary><p>开盘原条件通过 {d1['original']} 只。增强条件排除 {sum(d1['enhanced'].values())} 只，风险限制排除 {sum(d1['risk'].values())} 只，新增 {d1['new_orders']} 只。</p>
{''.join(f'<p>{escape(k)} · {n} 只</p>' for group in ('enhanced','risk') for k,n in d1[group].items())}</details>
<p class="note">离线演练 · 价格和账本均为虚构。切换时点只回放该版记录。D1 使用独立的当日模拟原档。</p></main>
<script>{text('wealth.js')}</script></html>'''
