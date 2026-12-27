"""四个日常入口只投影已生成的同批报告。归档按现有文件列链接。"""
import json
import re
from datetime import date
from html import escape

from . import assets, paths, report, web

BOARDS = {'first': '首板', 'ladder': '连板', 'pullback': '回调', 'breakout': '突破'}
ARCHIVES = ('AI进化中心', '专项研究', '趋势研究', '因子', '行情问答', 'AI研究', '发现', '事后复盘')
# M2 最小流程启用日，和每个归档的最后数据日分开记录。
RESEARCH_STOPPED = '2026-12-25'
FILES = dict(web.PAGES)
SCRIPT = assets.text('hubs.js')


def _num(v, fmt=',', suffix=''):
    return '—' if v is None else format(v, fmt) + suffix


def _pct(value, scale=1):
    if value is None:
        return '—'
    tone = 'up' if value > 0 else 'down' if value < 0 else ''
    return f'<span class="{tone}">{value * scale:+.2f}%</span>'


def _stamp(day):
    if not day:
        return '日期没取到'
    d = date.fromisoformat(day)
    return f'{d.year} 年 {d.month} 月 {d.day} 日'


def _tabs(group, names):
    return f'<div class="tabs" role="group" aria-label="{group}">' + ''.join(
        f'<button aria-pressed="{str(i == 0).lower()}" data-panel="{key}">{name}</button>'
        for i, (key, name) in enumerate(names)) + '</div>'


def _page(name, stamp, body, extra='', script=''):
    title = web.MAIN_LABELS.get(name, name)
    header = f'<header class="top"><h1>{title}</h1><span class="stamp">{stamp}</span></header>'
    return web._doc(title+' · 沪深主板', web.nav(name) + f'<main class="wrap">{header}{body}</main>' + extra,
                    SCRIPT + script, hub=True)


def _link(name, label='', *, file='', fragment='', local=False):
    href = file or FILES.get(name, name+'.html')
    cls = 'line local' if local else 'line'
    return f'<a class="{cls}" data-v="{name}" href="{href}{fragment}">{label or name}</a>'


def _followup(day):
    from . import automation
    data = automation._read(paths.DATA/'minute'/day/'quote-followup.json')
    if data.get('day') != day or data.get('through') != '15:00':
        return '普通轮巡股的延迟报价尚未核实。'
    summary = data.get('summary')
    values = []
    for delay in ('5','10','15'):
        row = summary.get(delay) if isinstance(summary,dict) else None
        if not isinstance(row,dict) or any(type(row.get(k)) is not int for k in ('due','exact','has_ask')) or not 0 <= row['has_ask'] <= row['exact'] <= row['due']:
            return '普通轮巡股的延迟报价尚未核实。'
        value = (f"有效 {row['exact']}/{row['due']}，有卖一价量 {row['has_ask']}" if row['due'] else '无到期观察')
        values.append(f'{delay} 分钟 · {value}')
    return '普通轮巡股首次触发后，按目标分钟核对。<br>'+'<br>'.join(values)+'<br>有报价不代表能成交。'


def _today(data, trend, pages, counts):
    from . import day_status
    day = data['day']
    preview = (paths.HOME/'offline_preview').is_file()
    hint = ('离线存档，行情不会刷新' if preview else
            '打开盘中页查看名单报价、资金和涨停池')
    target = '' if preview else ' id="today-quotes"'
    entry = '<div class="panel group quote-entry">' + _link('盘中',
        f'<span><b>盘中行情</b><span class="stamp"{target}>{hint}</span></span>') + '</div>'
    if not day:
        stamp = '离线存档预览 · 收盘日期没取到' if preview else '收盘日期没取到'
        return _page('今天', stamp, entry + '<p class="panel blank">还没有收盘摘要，行情和名单待更新。</p>')
    s = trend[-1]
    before = trend[-2] if len(trend) > 1 and trend[-2].get('day') == s.get('previous_day') else {}
    pulse = ''
    for key, title, tone in [('dt','跌停','down'), ('zt','涨停','up')]:
        n, prev = s.get(key), before.get(key)
        diff = '没取到' if n is None else '上日数据没取到'
        if n is not None and prev is not None:
            diff = f'比昨天{"多" if n > prev else "少"} {abs(n-prev)} 家' if n != prev else '和昨天相同'
        pulse += f'<div><b>{title}</b><strong class="{tone}">{_num(n)}</strong><span class="stamp">{diff}</span></div>'
    up, down = s.get('up'), s.get('down')
    spread = ''
    if up is not None and down is not None and up+down:
        spread = f'<div class="spread" aria-hidden="true"><i style="flex:{up}"></i><i style="flex:{down}"></i></div>'
    state = day_status._latest(paths.DATA/'mainline'/day)
    status = state.get('status') if state.get('day') == day else None
    status = status if status in ('正常','失败','部分缺失') else '没取到'
    indices = {r['code']:r.get('pct') for r in s.get('indices') or []}
    missing = [title for k,title in [('dt','跌停'),('zt','涨停'),('zb','炸板'),('zb_rate','炸板率'),('net_main','主板主力净额'),
                                      ('up','上涨'),('down','下跌')] if s.get(k) is None]
    if any(indices.get(code) is None for code in ('sh000001','sz399001')):
        missing.append('指数')
    if report.market_amount(s) is None:
        missing.append('成交额')
    marker = paths.day_dir(day)/'published.txt'
    published = marker.is_file() and marker.read_text('utf-8') in ('已发布','等盘中页')
    close = '收盘数据不全' if missing else '收盘已更新' if published else '收盘发布待核'
    detail = '、'.join(missing)+'没取到。' if missing else ''
    note = missing[0]+('等' if len(missing)>1 else '')+'缺失' if missing else '查看数据来源'
    if preview:
        note = '离线存档预览'
        gaps = [key for key in ('收盘原件','竞价、午间','封存','交单','结算','次日预案','成绩单','日终时限')
                if key in state.get('missing',[]) and state.get('day') == day]
        if status == '没取到':
            gaps.append('当日总状态')
        lack = '，副本缺'+'、'.join(gaps) if gaps else ''
        explanation = f'这是用 {day} 存档离线生成的预览{lack}，不代表线上运行状态。'
    else:
        explanation = '当日总状态 · ' + status
        if status != '正常':
            note = '总状态' + status
        if status in ('失败','部分缺失'):
            public = [key for key in ('收盘原件','竞价、午间','封存') if key in state.get('missing',[])]
            detail += ('待核对：'+'、'.join(public)+'。' if public else '其他环节待核对。')
    for name in ('盘中跟踪','消息中心','自动运行'):
        if (paths.REPORTS/FILES[name]).is_file():
            detail += _link(name,local=True)
    ladder = counts.get('ladder')
    promote = (f'昨天涨停的 {s["y_zt"]} 家里，今天有 {ladder} 家连板。'
               if s.get('y_zt') is not None and ladder is not None else '连板对照没取到。')
    bars = ''
    peak = max((r.get('dt') or 0 for r in trend), default=0)
    for row in trend:
        v = row.get('dt')
        bar = f'<i style="--w:{v/peak*100 if peak else 0:.2f}%"></i>' if v is not None else '<span>没取到</span>'
        label = row.get('day','')[5:].replace('-', ' 月 ')
        bars += f'<span>{label+" 日" if label else "—"}</span>{bar}<b>{_num(v)}</b>'
    tiers = ' · '.join(f'{int(k)} 板 {int(v)} 家' for k,v in (s.get('ladder') or {}).items() if int(k)>1)
    jumps = ''.join(f'<a data-v="机会" data-kind="{k}" href="机会.html#kind={k}">{v} <b>{_num(counts.get(k))}</b></a>'
                    for k,v in BOARDS.items())
    metrics = ''.join(f'<div><span class="sub">{k}</span><p class="big">{v}</p></div>' for k,v in (
        ('成交额', _num(report.market_amount(s), ',.0f', ' 亿')), ('炸板率', _num(s.get('zb_rate'), '.1%')),
        ('最高连板', _num(s.get('top_boards') if s.get('zt') is not None else None, '', ' 板'))))
    tabs = _tabs('盘面资料', [('close','复盘'),('auction','竞价'),('live','采样记录')])
    auction = re.search(r'<section id="auction"[^>]*data-day="(\d{4}-\d\d-\d\d)"',pages.get('复盘',''))
    auction_link = (_link('复盘', auction[1]+' · 查看竞价明细', fragment='#auction') if auction else
                    '<p class="row">竞价明细没取到</p>')
    minute = day_status.minute_summary(day)
    body = f'''{entry}<div class="panel leadbox"><div><div class="pulse">{pulse}</div><p class="sub">{promote}</p></div>
    <div><div class="flex"><b class="up">上涨 {_num(up)} 家</b><b class="down">下跌 {_num(down)} 家</b></div>{spread}
    <p class="caption">沪深主板 · 不含 ST 和平盘股</p></div>
    <details class="availability"><summary><span class="normal">{close}</span><span class="mid">{note}</span></summary>
    <div class="detail"><p>{explanation}</p><p>{detail}</p><p>资金 · {escape(s.get('flow_source') or '来源没取到')}，主板净额 {_num(s.get('net_main'), '+,.2f', ' 亿')}</p></div></details></div>
    <div class="block"><div class="period-head"><h2>盘面概况</h2>{tabs}</div>
    <div id="close" class="panel group market"><div class="market-grid"><div class="metrics3">{metrics}</div>
    <div class="jump-list">{jumps}</div></div><div><p class="caption">近 {len(trend)} 个交易日跌停家数</p><div class="barset">{bars}</div></div>
    <div class="flex row sub"><span>上证指数 {_pct(indices.get('sh000001'))}</span><span>深证成指 {_pct(indices.get('sz399001'))}</span></div>
    <details><summary>连板梯队<span class="sub">首板 {_num(counts.get('first'))} 家 · 连板 {_num(ladder)} 家</span></summary>
    <p class="detail">{tiers or ('没取到' if ladder is None else '没有连板')}</p></details>{_link('复盘','完整复盘')}</div>
    <div class="market panel group" id="live" hidden><div class="row">{day} 分钟采样存档<p class="sub">{minute}</p></div>
    <div class="row sub">{_followup(day)}</div></div>
    <div class="market panel group" id="auction" hidden>{auction_link}{_link('盘中','查看盘中竞价')}</div></div>'''
    return _page('今天', _stamp(day)+' · 周'+'一二三四五六日'[date.fromisoformat(day).weekday()]+'收盘', body)


def _held(day, recap):
    from . import automation
    if 'id="advice"' not in recap:
        return _page('持仓', _stamp(day), '<div class="panel group"><p class="row">收盘分析没取到，暂时无法核对标记的股票。</p>'
                     + (_link('复盘','查看复盘') if recap else '') + '</div>')
    # 沿用该批的体检说明和行情，浏览器只读用户自己保存的标记。
    advice = automation._embedded(recap,'advice')
    if advice.get('day') != day:
        return _page('持仓', _stamp(day), '<p class="panel blank">分析日期与收盘不一致，暂不展示。</p>')
    panel = re.search(r'<dialog id="adv".*?</dialog>',recap,re.S)[0]
    body = (_tabs('本机记录', [('positions','已标记'),('selected','已勾选')]) +
            '<p class="caption">'+day+' 收盘 · 标记仅保存在这个浏览器，不是真实账本，未同步到香港或其他设备。</p>'
            '<div id="positions" class="split"></div><div id="selected" class="split" hidden></div>'
            '<div class="panel group block"><button class="line" data-f="advice">分析所选 · 标记股票</button>'
            + _link('复盘','去复盘勾选',fragment='#lists') + '</div>')
    extra = panel + f'<script type="application/json" id="advice">{web._json(advice)}</script>'
    script = (assets.text('pick-list.js') + web.CARD_SCRIPT + '\nconst PICKED = new Set();\n' + web.ADVICE_SCRIPT
              + assets.text('hub-held.js'))
    return _page('持仓', '只看自己标记和勾选的股票', body, extra, script)


def _date_of(key, text):
    from . import automation
    if key == '行情问答' and 'id="evidence"' in text:
        return automation._embedded(text,'evidence').get('day','')
    if key == 'AI进化中心':
        match = re.search(r'完整收盘 (\d{4}-\d\d-\d\d)',text)
        return match[1] if match else ''
    if key == '专项研究':
        return max(re.findall(r'data-date="(\d{4}-\d\d-\d\d)"',text),default='')
    if key == 'AI研究':
        return max(automation._embedded(text,'records'),default='') if 'id="records"' in text else ''
    if key == '发现' and 'id="discover-data"' in text:
        return max(automation._embedded(text,'discover-data').get('dates',[]),default='')
    if key == '因子':
        # through 是前向登记分界日，不是复盘样本的最后交易日。
        data = automation._embedded(text,'factor-data')
        return (data.get('archive') or {}).get('end') or ''
    match = re.search(r'(\d{4}-\d\d-\d\d)(?: 收盘| 截至|</h[23]>)|(?:截至|数据日|研究日)\s*(\d{4}-\d\d-\d\d)', text)
    return next((v for v in match.groups() if v), '') if match else ''


def _ticker(item, source, reason, link):
    code, name = escape(item['code']), escape(item['name'])
    return f'''<details data-search="{code} {name}"><summary><span class="ticker">
    <span><b>{name}</b> <small class="stamp">{code[2:]}</small></span><span class="price">{_num(item.get('close'),'.2f')}</span>
    <span class="source">{source}</span><b class="change">{_pct(item.get('pct'))}</b><span class="why">{escape(reason)}</span>
    </span></summary><div class="detail">{link}</div></details>'''


def _ideas(data, pages, counts, dates):
    from . import daily_picks, automation
    day = data['day']
    def label(source, when):
        return f'{source} · {escape(when) if when else "日期没取到"}' + (' · 旧数据' if when and when < day else '')
    # 行按首次出现去重，各榜单独保留原始行号序列。
    stocks = {}
    order = {k:[] for k in BOARDS}
    for row in data['lists']:
        key = row['list']
        index, _, reasons = stocks.setdefault(row['code'], (len(stocks),row,{}))
        order[key].append(index)
        reasons[BOARDS[key]] = row.get('reason') or row.get('industry') or '原因没取到'
    options = ''.join(f'<option value="{k}" data-order="{web._json(order[k])}">{v} · {_num(counts.get(k))}</option>'
                      for k,v in BOARDS.items())
    tabs = _tabs('名单来源', [('boards','四榜'),('chosen','每日精选'),('next','明日候选'),('discover','发现')])
    rows = ''
    for _, row, reasons in stocks.values():
        reason = ' · '.join(f'{name}：{why}' if len(reasons)>1 else why for name,why in reasons.items())
        link = _link('复盘','查看原榜并勾选',fragment='#lists')
        if '个股分析' in pages:
            link += _link('个股分析','个股分析',fragment='#'+row['code']).replace('<a ',f'<a data-stock="{row["code"]}" ')
        rows += _ticker(row,'、'.join(reasons),reason,link)
    body = f'''<div class="filter">{tabs}</div><section id="boards"><div class="lookup">
    <label class="findbox"><svg width="18" height="18" viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><circle cx="7" cy="7" r="5.5"/><path d="M11 11l5 5"/></svg><input type="search" placeholder="名称或代码" aria-label="名称或代码" id="query"></label>
    <select id="kind" aria-label="榜单"><option value="">全部榜单</option>{options}</select></div>
    <p id="result" class="sub" role="status"></p><div class="panel group stocks" id="list">{rows}</div></section>'''
    records, bad = daily_picks.load()
    record = next((r for r in reversed(records) if r['packet']['date'] <= day), {})
    when = record.get('packet',{}).get('date','')
    chosen = record.get('answer',{}).get('picks')
    state = '没取到' if chosen is None else f'已封存 {len(chosen)} 只' if chosen else '当晚没有股票入选'
    if day in bad:
        when = day
        state = '当日原件核对未通过'
    origin = '规则选股和排序，AI 只写说明。' if record.get('answer',{}).get('market') and day not in bad else '规则选股和排序，AI 说明未核实。'
    body += f'<section id="chosen" hidden><p class="sub">{label("每日精选",when)} · 未经验证</p><div class="panel group"><div class="row">{state}<p class="sub">{origin}</p></div>'
    if '每日精选' in pages:
        body += _link('每日精选','查看封存理由和放弃条件')
    body += '</div></section>'
    rec = automation._read(paths.DATA/'recs'/f'{day}.json') if day else {}
    if rec.get('day') != day:
        rec = {}
    body += f'<section id="next" hidden><p class="sub">{label("明日候选",rec.get("day"))} · {"事前封存" if rec.get("forward") else "只供回看"}</p><div class="panel group stocks">'
    if not rec.get('items'):
        body += '<p class="row">'+('没有候选' if rec.get('items') == [] else '候选没取到')+'</p>'
    for item in rec.get('items',[]):
        body += _ticker(item,'明日候选',item.get('reason') or '依据没取到',escape(item.get('list_label') or '原榜没取到'))
    if (paths.REPORTS/'明日.html').is_file():
        body += _link('明日','完整候选与依据',local=True)
    body += '</div></section><section id="discover" hidden><div class="panel group">'
    for key in ('发现','个股分析'):
        text = label(key,dates.get(key))
        if key=='发现' and paths.core_only():
            text += f' · {RESEARCH_STOPPED} 已停用'
        body += _link(key,text) if key in pages else f'<p class="row">{key} · 没取到</p>'
    body += '</div></section>'
    return _page('机会',_stamp(day)+' · 收盘名单',body)


def _million(day):
    """公开页只取账户汇总，不带证券、成交、理由或待核明细。"""
    from . import automation
    book = automation._read(paths.DATA/'ai_million'/'account.json')
    last = (book.get('days') or [{}])[-1]
    if not last.get('day'):
        return '<div class="block"><h2>AI 百万账户 <small>模拟，单独记账</small></h2><div class="panel group"><p class="row empty">没取到日结</p></div></div>'
    notes = [_stamp(last['day'])+'日结']
    if last['day'] < day:
        notes.append('旧数据')
    if last.get('pending') or book.get('pending'):
        notes.append('暂估，部分成交或估值待核')
    if book.get('incomplete'):
        notes.append('回撤只按已核日结计算')
    equity, pnl = last.get('equity'), last.get('pnl')
    change = '待核' if pnl is None else f'<span class="{"up" if pnl > 0 else "down" if pnl < 0 else ""}">{pnl/100:+,.2f}</span>'
    return f'''<div class="block"><h2>AI 百万账户 <small>模拟，单独记账</small></h2><div class="panel group">
    <table class="score-grid" aria-label="AI 百万账户表现"><thead><tr><th>期末权益（元）</th><th>当日收益</th><th>累计收益</th><th>最大回撤</th><th>当日盈亏（元）</th></tr></thead><tbody>
    <tr><th scope="row">{'待核' if equity is None else f'{equity/100:,.2f}'}<span class="trades">当日 {change}</span></th><td>{_pct(last.get('daily_return'),100)}</td>
    <td>{_pct(last.get('total_return'),100)}</td><td>{_num(book.get('max_drawdown'),'.2%')}</td><td>{change}</td></tr></tbody></table></div>
    <p class="caption">{' · '.join(notes)}</p></div>'''


def _score(day, pages):
    from . import automation, scorecard
    card = automation._read(paths.DATA/'scorecard'/'scorecard.json')
    through = card.get('through')
    stamp = '数据截至 '+_stamp(through) if through else '成绩单没取到'
    if through and through < day:
        stamp += ' · 旧数据'
    answers = card.get('answers',[])
    questions = ''.join(f'<div class="row"><b>{escape(a["question"])}？</b><p class="sub">{escape(a["text"])}</p></div>' for a in answers)
    pairs = card.get('comparisons',[])
    ai = [r['n'] for r in pairs if r['control']=='规则名单']
    title = '模拟账户与规则的对照样本还不足' if not ai or max(ai)<20 else '模拟账户与规则名单的同日对照'
    info = ('A1、A2 各自与规则名单配对，至少需要 20 个完整批次。这里的结果不能说明独立 AI 选股更好。'
            if questions else '当期成绩单没取到，不能判断。')
    body = f'<div class="panel summary-note"><h2>{title}</h2><p class="sub">{info}</p>'
    if questions:
        body += f'<details><summary>查看各项样本量</summary><div class="questions">{questions}</div></details>'
    if day:
        from . import selection_study
        folder = paths.DATA/'selection-study'/day
        if folder.is_dir():
            statuses = []
            for group, name in [('rule','规则'),('ai','独立 AI'),('joint','协作')]:
                record = selection_study._record(folder, group)
                statuses.append(f'<p class="row">{name} · {escape(record["status"])}</p>')
            body += f'<details><summary>{day} 三组封存</summary>{"".join(statuses)}</details>'
        else:
            body += f'<p class="caption">{day} 暂无三组事前资料。</p>'
    body += '</div>' + _million(day) + '''<div class="block"><h2>对照账户 <small>各自记账，不含真实持仓</small></h2><div class="panel group">
    <table class="score-grid" aria-label="模拟账户表现"><thead><tr><th>账户</th><th>期末权益（元）</th><th>累计收益</th><th>最大回撤</th><th>成交</th></tr></thead><tbody>'''
    groups = ''
    pending = ''
    for name in ('A1','A2','D1'):
        account = card.get('accounts',{}).get(name,{})
        current, equity = scorecard.equity_text(account, through)
        if not current:
            if account:
                pending += f'<p class="caption">{name}：{escape(equity)}</p>'
            equity = '待核' if account else '—'
            account = {}
        n = _num(account.get('filled'),',',' 笔')
        body += f'''<tr><th scope="row">{name}<span class="trades">{n}</span></th><td>{escape(equity)}</td>
        <td>{_pct(account.get('cumulative'),100)}</td><td>{_num(account.get('max_drawdown'),'.2%')}</td><td>{n}</td></tr>'''
        rows = [r for r in pairs if r['source']==name]
        groups += f'<details><summary>{name}<span class="sub">{" · ".join(r["control"] for r in rows) or "没取到"}</span></summary>'
        for r in rows:
            groups += f'''<div class="row"><b>{r['control']}</b> · {escape(r['conclusion'])} {escape(r.get('warning',''))}
            <p class="sub">有数 {r['batches']} 批 · 本组 {_pct(r['left'],100)} · 对照 {_pct(r['right'],100)}</p></div>'''
        target = '决策' if name=='D1' else '模拟'
        if target in pages or (paths.REPORTS/FILES[target]).is_file():
            groups += _link(target,'查看 '+name+' 原账',fragment={'A1':'#p-now','A2':'#a2-now','D1':'#journal'}[name],local=target not in pages)
        groups += '</details>'
    body += f'''</tbody></table></div>{pending}<p class="caption">成交笔数按 A1、A2 买入委托和 D1 买卖指令计。— 表示没取到或估值待核。</p></div>
    <div class="block"><h2>同日对照 <small>只比较双方都有结果的批次</small></h2><div class="panel group">{groups}</div></div>'''
    links = ''.join(_link(k) if k in pages else f'<p class="row">{k} · 没取到</p>' for k in ('历史','体检','规则'))
    return _page('成绩', stamp, body+f'<div class="block"><h2>回看</h2><div class="panel group">{links}</div></div>')


def build(data, pages, trend):
    day = data['day']
    dates, links = {}, ''
    for key in (*ARCHIVES,'个股分析'):
        if key=='事后复盘':
            file = max(paths.REPORTS.glob('????-??-??-事后复盘.html'),default=None)
            if not file:
                continue
        else:
            file = paths.REPORTS/FILES.get(key,key+'.html')
        if key not in pages and not file.is_file():
            continue
        try:
            text = pages.get(key) or file.read_text('utf-8')
            dates[key] = file.name[:10] if key=='事后复盘' else _date_of(key,text)
        except (OSError,ValueError,IndexError,TypeError):
            dates[key] = ''
        if key=='个股分析':
            continue
        status = f'<span>{RESEARCH_STOPPED} 已停用</span>' if paths.core_only() and key!='事后复盘' else ''
        stamp = '数据 '+escape(dates[key]) if dates[key] else '数据日期没取到'
        label = f'{"因子研究" if key=="因子" else key}<span class="stamp">{stamp}{status}</span>'
        links += _link(key,label,file=file.name,local=key not in pages)
    counts = {k:sum(r['list']==k for r in data['lists']) for k in BOARDS} if day else {}
    if not trend or trend[-1].get('zt') is None:
        for key in ('first','ladder'):
            counts.pop(key,None)
    return {'今天':_today(data,trend,pages,counts), '持仓':_held(day,pages.get('复盘','')),
            '机会':_ideas(data,pages,counts,dates), '成绩':_score(day,pages),
            '归档':_page('归档','研究与回看','<div class="panel group archives">'+links+'<p class="row empty">暂无可用归档</p></div>')}
