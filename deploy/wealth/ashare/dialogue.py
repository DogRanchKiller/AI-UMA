"""本机行情问答的公开证据和事后核对。原判断只读事前封存，结果单列。"""
from collections import Counter
from datetime import date, datetime
import json
import math

import pandas as pd

from . import assets, board, decision_feed, decision_sim as sim, exchange_calendar, flow_audit, lens_attribution, paths, radar, web, web_stock


def _due(day, steps):
    current = date.fromisoformat(day)
    for _ in range(steps):
        if current.year not in exchange_calendar.HOLIDAYS:
            return None
        if current.month == 12 and current.year + 1 not in exchange_calendar.HOLIDAYS and current.day >= 29:
            # 交易所日历尚未跨年，不能把下一年周一直接当作到期日。
            if not any(exchange_calendar.is_session(date(current.year, 12, d)) for d in range(current.day+1, 32)):
                return None
        current = exchange_calendar.next_session(current)
        if not current:
            return None
    return str(current)


def _plans(data, day, notes):
    # 按原计划的目标日找结果，不能用下一份有行情的快照顶替。
    plans = []
    for path in sorted((sim._root()/'plans').glob('????-??-??.json'), reverse=True):
        if path.stem > (_due(day, 1) or day):
            continue
        if len(plans) == 5:
            break
        try:
            plan = sim._read(path)
            stamp = datetime.fromisoformat(plan['sealed'])
            if stamp.tzinfo is None:
                raise ValueError('封存时区未核')
            stamp = stamp.astimezone(sim.BJ)
            target = str(sim._seal_target(plan, stamp, path.stem))
            signal = plan['day']
            when = datetime.fromisoformat(plan['dataTime'])
            if when.tzinfo is None:
                when = when.replace(tzinfo=sim.BJ)
            if not signal <= str(when.astimezone(sim.BJ).date()) or when > stamp:
                raise ValueError('资料晚于封存或错日')
            rows, groups = lens_attribution._groups(plan)
            quotes = data['market'].get(target, {}).get('rows', {}) if target <= day else {}
            candidates = {}
            skipped = []
            missing = 0
            for c in sorted(groups['全板基准']):
                r = rows.get(c)
                original = plan['scan'].get(c) or '初筛无形态'
                if r:
                    original = '；'.join([r['method']+' · '+r['action'], r['reason'], *r['why'][:2],
                                         *r['against'][:2], *r['caution'][:1], *['缺'+k for k in r['missing']]])
                else:
                    original = '未进详评 · '+original
                pct = quotes[c][2] if c in quotes else None
                if pct is not None and not math.isfinite(pct):
                    pct = None
                if pct is None:
                    missing += 1
                elif not r or (not r.get('held') and c not in groups['委托']):
                    skipped.append((pct, c))
                candidates[c] = [original, pct, bool(r and r.get('held'))]
            skipped.sort(reverse=True)
            examples = [c for pct, c in skipped[:3] if pct > 0]
            plans.append(dict(signal=signal, sealed=stamp.strftime('%Y-%m-%d %H:%M:%S'), target=target,
                              version=plan['version'], rows=candidates, missing=missing, skipped=len(skipped),
                              positive=sum(pct > 0 for pct, _ in skipped), examples=examples,
                              orders=sorted(groups['委托']), source=data['market'].get(target, {}).get('quote')))
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            notes.append(f'{path.stem} D1 封存或资料时间待核，未纳入。')
    if not plans:
        notes.append('缺可核 D1 封存，不能推断此前有无遗漏。')
    return plans


def _announcements(data, day, notes):
    # 同一标题可能多次出现在七日窗口。以首次可核补数日收盘为起点，不倒填公告日。
    events = {}
    for d in sorted(k for k in data['market'] if k <= day)[-5:]:
        feed = decision_feed.read(d, previous_funds=False)
        _, groups, _, stamp = web_stock._disclosures(d, feed)
        archive = paths.DATA / 'dialogue/events' / f'{d}.json'
        source = ''
        if not groups and archive.is_file():
            try:
                saved = json.loads(archive.read_bytes())
                _, groups, _, stamp = web_stock._disclosures(d, saved)
                source = saved['origin']
            except (ValueError, KeyError, TypeError, AttributeError, OSError):
                groups = {}
                stamp = '留档待核'
        elif groups and d == day:
            from .daily import _write_text
            saved = dict(day=d, updated=feed['updated'], reports={}, start=feed.get('start'),
                         failures=feed.get('failures', []), news={c: g for c, g in groups.items() if board.is_main(c)},
                         origin='问答同日留档')
            _write_text(web._json(saved), archive)
        if not groups:
            notes.append(f'{d} 公告覆盖待核（{stamp}）。')
            continue
        if source:
            notes.append(f'{d} 当前补数未通过同日核对，公告取自{source}（{stamp}）。')
        for code, group in groups.items():
            if not board.is_main(code) or code not in data['market'][d].get('rows', {}):
                continue
            for row in group['rows']:
                key = code, row['day'], row['title']
                if key in events:
                    continue
                following = _due(d, 1)
                market = data['market'].get(following, {}) if following and following <= day else {}
                quote = market.get('rows', {}).get(code)
                events[key] = dict(code=code, seen=d+' '+stamp, source=group['source'], archive=source, published=row['day'],
                                    title=row['title'], url=row['url'], tags=row['tags'], complete=group['complete'],
                                    target=following, pct=quote[2] if quote else None,
                                   quote=market.get('quote', ''))
    return sorted(events.values(), key=lambda r: (r['seen'], bool(r['tags']), r['published']), reverse=True)


def blind(day):
    """只读研究报告，缺答仅在信号日之后回顾，不展示当日未交卷题目。"""
    from . import automation
    from .lab import blind as sealed

    stage = {}
    output = dict(day='', summary='缺可核的历史盲评报告。', rows=[])
    try:
        report = sim._read(paths.DATA/'research/model-lab/latest.json')
        if report['day'] > day:
            raise ValueError('报告晚于收盘截面')
        stage = report['stages']['7']
        rows = []
        for case in stage['checks'] + [c for c in stage.get('omissions', []) if c['date'] < report['day']]:
            if case['date'] > report['day'] or not board.is_main(case['code']):
                raise ValueError('答卷日期或范围待核')
            due = _due(case['date'], 1 + case['horizon'])
            net = case['net_pct']
            scored = (net is not None and math.isfinite(net) and due and due <= report['day']
                      and (not case.get('exit') or due <= case['exit'] <= report['day']))
            votes = [a['p_net_positive'] for a in case['answers'] if a['p_net_positive'] is not None]
            verdict = ''
            if scored:
                votes = [v for v in votes if v != .5]
                same = sum((v > .5) == (net > 0) for v in votes)
                verdict = f'，方向一致 {same}/{len(votes)}' if votes else '，无方向判断'
            views = []
            if 'facts' in case:
                def indicators(values):
                    return '，'.join(f"{label} {values[k]}{unit}" if values.get(k) is not None else label+' 缺数'
                                    for k,label,unit in [('r1','涨跌','%'), ('vx','量比',''), ('gap_ma5','距5日线','%'), ('gap_ma20','距20日线','%')])
                views.append('题包原值：' + indicators(case['facts']))
                if case.get('entry'):
                    views.append(f"{case['entry']} 收盘：" + indicators(case['after']))
                if case.get('missing'):
                    views.append('缺答：' + '、'.join(case['missing']))
                if scored and case.get('exit'):
                    views.append(f"开盘复算：{case['entry']} {case['open']} × {case['adj']:.6g} → "
                                 f"{case['exit']} {case['exit_open']} × {case['exit_adj']:.6g}，扣 {case['cost']:.1%}。")
            for a in case['answers']:
                views.append(f"{a['reviewer']}（{_stance(a)}）：{a['evidence']} 反例：{a['risk']} 失效：{a['invalidate']}"
                             + (' 复核：'+a['recheck'] if a.get('recheck') else ''))
            rows.append(dict(code=case['code'], signal=case['date'], horizon=case['horizon'],
                              target=due, net=net if scored else None, verdict=verdict,
                              origin=case.get('origin'), status=case.get('status'), exit=case.get('exit'),
                              unanswered=not case['answers'], missing=case.get('missing', []), views=views))
        output.update(day=report['day'], summary=stage['summary'], rows=rows, issues=stage.get('metrics', {}).get('issues', []))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        stage = {}
    if day >= sealed.START:
        receipt = automation._blind(day, stage)
        if receipt == '3/3':
            receipt += '，已计入模型'
        elif receipt != '无题':
            # 题包早于交卷。旧报告中的「无人作答」不能覆盖已核实的当晚回执。
            output['rows'] = [r for r in output['rows'] if r['signal'] != day]
            output['summary'] = '本日答卷尚未全部核入，暂不引用报告合计。往日缺答单列。'
        output['receipt'] = f'{day} 限时回执 {receipt}'
    return output


def _stance(answer):
    p = answer['p_net_positive']
    if answer['role'] == 'challenge':
        return '反方'
    if p is None or p == .5:
        return '无方向'
    return '偏正' if p > .5 else '偏非正'


def _history(data, days):
    history = {}
    for d in days:
        m = data['market'].get(d, {})
        rows = m.get('rows')
        if not rows:
            continue
        sectors = flow_audit.industry_day(flow_audit.inspect(d, len(rows)), pd.Series({c: r[1] for c, r in rows.items()}))
        history[d] = dict(quote=m['quote'], source=m['flow'], sectors=sectors['sectors'],
                          fallback=sectors['fallback'], unmapped=sectors['unmapped'], splitNote=m.get('splitNote'),
                          morning=m.get('morning', {}), rows={c: [r[3], r[2], r[5]] for c, r in rows.items()})
    return history


def build(data, report):
    day = report['day']
    notes = []
    fields = ('name', 'industry', 'pct', 'close', 'vx', 'ma20', 'high20', 'r5', 'r20', 'lists', 'nets',
              'am', 'pm', 'splitIssue', 'earnings', 'theme', 'rank', 'valuation', 'change', 'atr', 'cross', 'ft')
    stocks = {c: {k: q[k] for k in fields} for c, q in report['stocks'].items()}
    for c, q in report['stocks'].items():
        if (group := q['events']):
            stocks[c]['coverage'] = dict(source=group['source'], start=group['start'], complete=group['complete'], count=len(group['rows']))
    notes.append(f"{day} {report['updated']} · {len(stocks)} 只中，财报 {sum(bool(q['earnings']) for q in stocks.values())} 只，"
                 f"估值至少一项 {sum(bool(q['valuation']) for q in stocks.values())} 只，公告查询 {sum('coverage' in q for q in stocks.values())} 只。")
    return dict(day=day, quote=report['quote'], days=report['days'], sources=report['sources'],
                 updated=report['updated'], disclosureVersion=report.get('disclosureVersion'),
                 fallback=report['fallback'], stocks=stocks, groups=report['groups'],
                 linked=report['linked'], industryFallback=report['industryFallback'], history=_history(data, report['days']),
                plans=_plans(data, day, notes), events=_announcements(data, day, notes), notes=notes)


def intraday(days):
    result = []
    for d in days:
        stocks = {}
        counts = Counter()
        for code, s in d['stocks'].items():
            if not s.get('expected'):
                continue
            events = []
            for e in s['events']:
                changes = []
                if e['label'] == '缺数中断':
                    changes.append('缺数中断')
                for key, label in [('on', '符合'), ('off', '失效'), ('lost', '转待核')]:
                    if e.get(key):
                        changes.append(label+'：'+'、'.join(radar.KINDS[i] for i in e[key]))
                events.append([e['at'], e.get('received'), e['label'], '；'.join(changes), e['basis']])
            if events:
                counts['changed'] += 1
                counts['interrupted'] += int(any(e['label'] == '缺数中断' or e.get('lost') for e in s['events']))
                counts['failed'] += int(any(e['off'] for e in s['events']))
            active = [radar.KINDS[i] for i,v in enumerate(s.get('checks') or []) if v and i != radar.TIMING_ALIAS]
            stocks[code] = dict(at=s.get('at'), received=s.get('received') if s.get('checks') else None,
                                 basis=s['basis'] if s.get('checks') else s.get('issue', '未见有效报价'), active=active, events=events)
        result.append(dict(day=d['day'], through=d['through'], prior=d['prior'], replay=d['reconstructed'],
                           stocks=stocks, counts=dict(counts)))
    return result


def live_evidence(day, days):
    from . import ai_relay

    return dict(minutes=intraday(days), blind=blind(day), closeReview=ai_relay.close_history(day))


def write(*, data=None, report=None, days=None):
    """盘后更新只读证据，分钟任务只合并已生成的资料，不重跑全板研究。"""
    from .daily import _write_text
    cache = paths.DATA / 'dialogue/close.json'
    if data is not None:
        base = build(data, report)
        _write_text(web._json(base), cache)
    elif cache.is_file():
        base = json.loads(cache.read_bytes())
    else:
        return
    if days is None:
        days = []
        for path in sorted((paths.DATA/'minute').glob('????-??-??/radar.json'), reverse=True)[:5]:
            try:
                item = json.loads(path.read_bytes())
                if item['day'] != path.parent.name:
                    raise ValueError('日期不符')
                days.append(item)
            except (OSError, ValueError, KeyError, TypeError):
                base['notes'].append(f'{path.parent.name} 盘中回放缺档或错日。')
    base.update(live_evidence(base['day'], days))
    _write_text(page(base), paths.REPORTS/'行情问答.html')


def refresh(days=None):
    from .daily import log
    try:
        write(days=days)
    except Exception as exc:
        log(f'行情问答未刷新：{type(exc).__name__}: {exc}')


def page(base):
    body = '''<main class="wrap discover dialogue"><header class="top"><div><h1>行情问答</h1>
    <p id="as-at"></p></div><a class="link" href="消息中心.html">消息中心</a></header>
    <p class="note" id="fresh"></p>
    <form id="ask"><input type="text" id="question" autocomplete="off" aria-label="行情问题" required maxlength="240"
    placeholder="股票名或代码，例如茅台资金"><button type="submit" class="more pri">提问</button></form>
    <div class="actions" id="suggest"></div><p class="note" id="scope">本机查证 · 可连续追问，关闭页面即清空。AI 盲评另标来源。</p>
    <div id="answer" aria-live="polite"></div><details id="history" hidden><summary>此前对话</summary><div></div></details>
    <section><h2>主动复盘</h2><div id="review"></div></section>
    <details><summary>来源与缺口</summary><div id="notes"></div></details>
    <noscript>请启用 JavaScript 查看本机行情和复盘。</noscript></main>
    <script type="application/json" id="evidence">''' + web._json(base) + '</script>'
    script = '\n;\n'.join(assets.text(name+'.js') for name in ('trade-cost', 'stock-entry', 'dialogue'))
    return web._doc('行情问答', web.nav('行情问答') + body, script,
                    assets.text('discover.css') + assets.text('dialogue.css'))


if __name__ == '__main__':
    # Camber 对话仅取所问标的的证据，避免把整页行情或浏览器私有输入送入上下文。
    import argparse
    parser = argparse.ArgumentParser(description='只读查询行情问答证据（名称或六位代码）')
    parser.add_argument('stock', nargs='+')
    args = parser.parse_args()
    base = json.loads((paths.DATA/'dialogue/close.json').read_bytes())
    matched = {}
    for term in args.stock:
        matches = [c for c,q in base['stocks'].items() if term in (c, c[2:], q['name'])]
        if not matches:
            matches = [c for c,q in base['stocks'].items() if term in q['name']]
        if len(matches) != 1:
            parser.error('请给出唯一的主板名称或代码：' + '、'.join(matches[:6]))
        matched[matches[0]] = base['stocks'][matches[0]]
    reviews = blind(base['day'])
    reviews['rows'] = [r for r in reviews['rows'] if r['code'] in matched]
    record = {k: base[k] for k in ('day','quote','days','sources','linked','notes','fallback')}
    record.update(stocks=matched, blind=reviews, events=[e for e in base['events'] if e['code'] in matched],
                  plans=[dict(signal=p['signal'], sealed=p['sealed'], target=p['target'], quote=p['source'],
                              evidence={c: dict(original=p['rows'][c][0], targetDayPct=p['rows'][c][1],
                                                simulatedOrder=c in p['orders']) for c in matched if c in p['rows']})
                         for p in base['plans']])
    for path in sorted((paths.DATA/'minute').glob('????-??-??/radar.json'), reverse=True)[:1]:
        current = json.loads(path.read_bytes())
        if current['day'] == path.parent.name:
            current['stocks'] = {c:s for c,s in current['stocks'].items() if c in matched}
            record['minutes'] = intraday([current])[0]
            for s in record['minutes']['stocks'].values():
                s['events'] = s['events'][-3:]
    print(web._json(record))
