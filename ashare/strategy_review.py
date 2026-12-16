"""研究记录按日自动生成，使用本机同日资料和此前收盘记录。"""
import json
from collections import Counter
from html import escape

from . import daily, decision_auto, decision_feed, paths


METHODS = ('短线接力', '波段趋势', '均值回归', '事件驱动', '成长投资', '价值投资', '红利投资', '指数配置')


def build(data):
    day = data['day']
    feed = data['feed']
    groups = {name: [] for name in METHODS}
    stocks = data['stocks']
    plan = data['simulation']['plan']
    pending = Counter()
    pool = list(dict.fromkeys([*data['candidates'], *data['extra'], *(r['code'] for r in plan['rows'])]))
    for code in pool:
        q = stocks.get(code)
        if not q:
            pending['行情'] += 1
            continue
        r = decision_auto._assess(data, code, q)
        pending.update(r['missing'])
        warnings = r['against'] + r['caution'] + ['缺' + x for x in r['missing']]
        item = dict(code=code, name=q['name'], evidence='，'.join(r['why']),
                    risk='，'.join(warnings) or '后续核对资金和量价条件是否延续')
        method = {'成长观察':'成长投资', '价值观察':'价值投资'}.get(r['method'],r['method'])
        if method in groups:
            groups[method].append(item)
        for label, terms in [('事件驱动', (*decision_auto.EVENTS, '业绩快报', '增持', '回购', '重组', '限售')),
                             ('红利投资', ('权益分派', '现金分红', '利润分配', '派息'))]:
            hits = [n for n in feed['news'].get(code, {}).get('rows', [])
                    if feed.get('start','') <= n['day'] <= day and any(t in n['title'] for t in terms)]
            if hits:
                text = '、'.join(f"{n['day']} {n['title']}" for n in hits)
                groups[label].append(dict(item, evidence=text, risk='仅据标题，实施情况与到账金额待核。' + item['risk']))
    for fund in data['allocation']['funds']:
        rows = fund['rows'][-60:]
        if not rows or rows[-1][0] != day:
            pending['ETF 收盘'] += 1
            continue
        price, nav = rows[-1][1:3]
        avg = sum(x[1] for x in rows)/60 if len(rows) == 60 else None
        premium = f'折溢价 {price/nav-1:+.2%}' if nav else '净值待核'
        groups['指数配置'].append(dict(code=fund['code'],name=fund['name'],evidence=f'收盘 {price:.3f}，{premium}',
                                     risk=f'60 期均价 {avg:.3f}' if avg else '不足 60 期'))
    folder = paths.DATA / 'decision' / 'research'
    dates = data['dates']
    # 只比较上一市场日真正留存的名单，跨停牌不补价。
    previous = folder / f'{dates[-2]}.json' if len(dates) > 1 else None
    review = {}
    issue = ''
    if previous and previous.is_file():
        try:
            prior = json.loads(previous.read_text(encoding='utf8'))
            if prior['day'] != dates[-2] or set(prior['groups']) != set(METHODS):
                raise ValueError('日期或方法不符')
            for name, items in prior['groups'].items():
                if name == '指数配置' or not items:
                    continue
                codes = {x['code'] for x in groups[name]}
                changes = [stocks[x['code']]['pct'] for x in items if stocks.get(x['code'],{}).get('pct') is not None]
                review[name] = dict(total=len(items), same=sum(x['code'] in codes for x in items),
                                    valid=len(changes), mean=sum(changes)/len(changes) if changes else None)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            review = {}
            issue = f'{dates[-2]} 研究存档无法核对，已跳过上日比较。'
    return dict(day=day, count=len(pool), pending=dict(pending), groups=groups, review=review, issue=issue,
                source=feed.get('updated'), checked=sum(c in feed['news'] for c in pool))


def save(study):
    result = study.get('autoResearch')
    if not result or not result['source'] or study['fallback']:
        return
    path = paths.DATA / 'decision' / 'research' / f"{result['day']}.json"
    at = decision_feed.batch_time(result['source'])
    plan = study.get('simulation', {}).get('plan', {})
    if not at or str(at.date()) != result['day']:
        return
    if plan.get('sealed'):
        if result['source'] != plan.get('dataTime'):
            return
        if path.is_file() and json.loads(path.read_bytes()).get('source') == result['source']:
            return
    try:
        daily._write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), path)
    except (OSError, ValueError) as exc:
        daily.log(f'自动研究存档失败 {exc}')


def panel(result):
    if not result:
        return '<p class="note">本期自动研究记录待核。</p>'
    checks = '、'.join(f'{escape(k)}不足 {v} 项' for k,v in result['pending'].items()) or '未发现缺项'
    parts = [f'<div class="panel pad"><h2>自动研究记录 <small>{escape(result["day"])}</small></h2>',
             f'<p>候选与模拟持仓共 {result["count"]} 只，已核公告 {result["checked"]} 只。缺项按股票分别计数。</p>',
             f'<p class="note">{checks}。技术和财报按 D1 主方法归类，事件和红利可重叠。</p>']
    if result.get('issue'):
        parts.append(f'<p>{escape(result["issue"])}</p>')
    for name, items in result['groups'].items():
        parts.append(f'<details><summary>{escape(name)} · {len(items)} 项</summary>')
        if name in result['review']:
            r = result['review'][name]
            change = '—' if r['mean'] is None else f"{r['mean']:+.2f}%"
            parts.append(f"<p>上日 {r['total']} 只，仍入组 {r['same']} 只。{r['valid']} 只今日平均涨跌 {change}。</p>")
        if not items:
            parts.append('<p>已核资料中未匹配，缺项见上方。</p>')
        for item in items:
            text = escape(item['name'])
            if name != '指数配置':
                text = f'<a href="#company/{escape(item["code"])}">{text}</a>'
            parts.append(f'<p>{text}　{escape(item["evidence"])}</p><p class="note">{escape(item["risk"])}</p>')
        parts.append('</details>')
    return ''.join(parts) + '</div>'
