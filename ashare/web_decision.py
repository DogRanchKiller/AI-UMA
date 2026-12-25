"""本机决策页。跨页只传股票代码，个人计划和账户不会写进静态文件。"""
from __future__ import annotations

import base64
import gzip
import json
import logging
from datetime import date
from html import escape

from . import assets, exchange_calendar, overseas, paths, strategy_review, web, web_lab
from . import lens_attribution, lens_cases, lens_flow, lens_fundamentals, lens_market, lens_methods, lens_trend, lens_validation

VIEWS = (('overview', '概览'), ('insights', '综合研究'), ('company', '公司与估值'), ('plans', '研究记录'), ('risk', '仓位风险'),
         ('journal', '成交归因'), ('study', '方法验证'), ('lab', '模型研究'), ('allocation', '指数配置'))
PANELS = ('company', 'sizing', 'journal', 'method-study', 'allocation', 'insights')
LENSES = {'market': ('市场环境', lens_market), 'flow': ('资金行为', lens_flow),
          'trend': ('走势阶段', lens_trend), 'methods': ('策略与进出', lens_methods),
          'fundamentals': ('企业质量', lens_fundamentals), 'cases': ('正反案例', lens_cases),
          'attribution': ('决策归因', lens_attribution), 'validation': ('验证进度', lens_validation)}


def refresh_insights(data, desk, keys=LENSES):
    # 各项研究独立出结果。坏档不能让已算出的其他研究和模拟账本一起消失。
    insights = desk.setdefault('insights', {})
    for key in keys:
        label, module = LENSES[key]
        try:
            report = module.build(data, desk)
            json.dumps(report, allow_nan=False, ensure_ascii=False)
            insights[key] = dict(report, label=label)
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError):
            logging.getLogger(__name__).exception('%s研究未生成', label)
            insights[key] = dict(label=label, unavailable=True, title='资料待核', summary='本次研究未生成，请检查本机存档和运行日志。')


def _tracking(days, codes):
    """只带全市场可核的时点摘要。浏览器选择及代码交接文件不进入决策数据。"""
    from . import plan_review, user_picks

    result = []
    for day in reversed(days[-5:]):
        snapshots = plan_review._snapshots(day, codes)
        quotes = user_picks._quotes(day, codes)
        auction = {}
        for code, row in snapshots.items():
            if 'auction' not in row:
                continue
            a, q = row['auction'], quotes.get(code)
            if not q or q['open'] != a['price'] or abs((a['price']/q['preclose']-1)*100-a['pct']) > .011:
                auction[code] = None
            else:
                auction[code] = a['price']
        item = dict(day=day, auction=auction, samples={})
        result.append(item)
        path = paths.DATA / 'minute' / day / 'radar.json'
        if not path.is_file():
            continue
        try:
            radar = json.loads(path.read_bytes())
            if radar['day'] != day:
                raise ValueError('跟踪日期不符')
            samples = {c: [s['valid'], s['expected'], s['outside']] for c, s in radar['stocks'].items()
                       if c in codes and s['expected']}
            item.update(through=radar['through'], uncovered=radar.get('uncovered', 0), samples=samples)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            logging.getLogger(__name__).exception('%s 盘中跟踪摘要不可用', day)
    return result


def build(data, *, update=False):
    from . import allocation, company, decision_auto, decision_feed, decision_sim, evidence, method_study

    source = data['desk']
    day = source['day']
    market = data['market'][day]
    if not source['stocks'] or day not in data['dates']:
        raise ValueError('缺少同日主板数据')
    end = data['dates'].index(day) + 1
    stocks = {}
    for code, quote in source['stocks'].items():
        series = data['price'].get(code, [])[:end]
        # 仅用复权收盘算相对走势和相关性，图上折回研究日的价格。
        stocks[code] = dict(quote, series=series, lists=market['lists'].get(code, '' if market['complete'] else None))
    archive = paths.DATA / 'recs' / f'{day}.json'
    try:
        rec = json.loads(archive.read_text(encoding='utf-8'))
        top = [item['code'] for item in rec.get('items', [])] if rec.get('day') == day else []
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        top = []
    feed = decision_feed.read(day)
    candidates = list(market['lists'])
    flows = evidence.flows(day)
    extra = decision_sim.sealed_extra(day, candidates)
    if extra is None:
        extra = decision_auto.shortlist(data, flows)
    quotes = feed.pop('quotes')
    feed['values'] = {c: decision_feed.multiples(stocks[c]['close'], quotes.get(c, {}), feed['reports'].get(c, {}))
                      for c in set(candidates + extra) | quotes.keys() | feed['reports'].keys() if c in stocks}
    funds = allocation.build(day)
    decision_feed.extend_funds(funds, feed.pop('funds'))
    feed.update(quote=market.get('quote'), flow=market.get('flow'), complete=market['complete'])
    summary = evidence._summary(day) or {}
    core = paths.core_only()
    result = dict(day=day, stocks=stocks, dates=data['dates'][:end], bookDates=source['bookDates'],
                  recap={k: summary.get(k) for k in ('mood', 'zt', 'zb', 'dt')},
                  top=top, breadth=source['breadth'], candidates=candidates, extra=extra, feed=feed,
                  fallback=day != data['dates'][-1], errors=data['errors'], flows=flows,
                  company=None if core else company.build(day, stocks),
                  study=None if core else method_study.build(day), allocation=funds)
    result['simulation'] = decision_sim.report(dict(result, overhead=source['overhead']), update=update)
    if core:
        # 两项仅供展示，不让扩展资料异常挡在 D1 账页和预案之前。
        result.update(company=company.build(day, stocks), study=method_study.build(day))
    sim = result['simulation']
    if sim.get('trial'):
        # 原批对照和封存核验完成后才读补查资料，完整重筛不经过封存、结算入口。
        fresh = decision_auto.shortlist(data, flows)
        added = set(fresh) - set(extra)
        supplement = decision_feed.trial_feed(day, added)
        if supplement:
            for c in added:
                report = supplement['reports'][c]
                feed['reports'][c] = report
                feed['news'][c] = supplement['news'][c]
                feed['values'][c] = decision_feed.multiples(stocks[c]['close'], supplement['quotes'][c], report)
            full = decision_auto.decide(dict(result, extra=fresh, overhead=source['overhead']), sim['account'])
            sim['rescreen'] = dict(full, added=len(added), updated=supplement['updated'])
    try:
        result['autoResearch'] = strategy_review.build(result)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        from . import daily
        daily.log(f'自动研究记录未生成 {type(exc).__name__} {str(exc)[:120]}')
    refresh_insights(data, result)
    result['tracking'] = _tracking(source['bookDates'], stocks)
    # 在 D1 和各专项核验之后附加。海外指数可比个股档更新，只供本机观察。
    result['world'] = overseas.latest(day)
    from . import supplement_close
    result['supplement'] = supplement_close.build(day, stocks)
    if extra := result['supplement']:
        filename = f"{extra['day']}-事后复盘.html"
        if (paths.REPORTS / filename).is_file():
            extra['recap'] = filename
    target = exchange_calendar.next_session(date.fromisoformat(day))
    result['nextSession'] = target and target.isoformat()
    return result


def page(data):
    # 全市场多期财报只供公司页使用，首开概览不解析它，也不修改共用的研究输入。
    company = data.get('company', {})
    if company.get('quality'):
        company = company.copy()
        raw = web._json(company.pop('quality')).encode('utf8')
        company['packedQuality'] = base64.b64encode(gzip.compress(raw, compresslevel=5, mtime=0)).decode('ascii')
        data = {**data, 'company': company}
    links = ''.join(f'<a href="#{key}" data-view="{key}">{name}</a>' for key, name in VIEWS)
    panels = {'lab': web_lab.panel(data['day'])}
    sections = ''.join(f'<section id="{key}" aria-label="{name}" hidden>{panels.get(key, "")}</section>'
                       for key, name in VIEWS)
    day = escape(data['day'])
    body = f'''<main class="wrap desk">
    <header class="top"><div><h1>投资决策</h1><p>{day} 收盘 · {len(data['stocks']):,} 只主板股票 · <a href="趋势研究.html">趋势研究</a> · <a href="自动运行.html">自动运行核对</a></p></div>
    <div class="desk-find"><form id="desk-search" role="search">
      <input type="search" aria-label="查股票代码或名称" id="desk-query" autocomplete="off" placeholder="股票名称或代码" required>
      <button class="more" type="submit">查看</button></form><div id="desk-results" class="panel" hidden></div></div></header>
    <p id="desk-message" role="status" hidden></p><noscript>请启用 JavaScript 查看个股详情和本机记录。</noscript>
    <nav class="desk-tabs" aria-label="决策工具">{links}
      <select id="desk-switch" aria-label="切换决策工具">{''.join(f'<option value="{key}">{name}</option>' for key, name in VIEWS)}</select>
    </nav>
    <section id="pick-risk" class="panel pad" aria-label="所选组合核对" hidden></section>
    <section id="desk-brief" aria-label="今日概览" hidden></section>
    <section id="daily-desk" aria-label="盘后自动计算" hidden></section>
    <section id="auto-research" hidden>{strategy_review.panel(data.get('autoResearch'))}</section>
    <div id="desk-stock"></div>{sections}
    <footer class="note">个人记录保存在当前浏览器。更换浏览器或清理网站数据前，请先导出记录。行情截至 {day}，行业缺失时采用本机归类。</footer>
    </main><script type="application/json" id="desk-data">{web._json(data)}</script>'''
    scripts = ('daily-change', 'pick-list', 'decision', 'research-plan', 'decision-sim', 'trade-cost', 'stock-entry',
               'stock-account', *PANELS, 'decision-summary', 'pick-risk')
    js = '\n;\n'.join(assets.text(f'{name}.js') for name in scripts)
    css = '\n'.join(assets.text(f'{name}.css') for name in ('decision', *PANELS)
                    if (assets.DIR / f'{name}.css').is_file())
    return web._doc('投资决策 · 沪深主板', web.nav('决策') + body, js, css)


def markdown(data):
    b = data['breadth']
    lines = [f"# 投资决策 · {data['day']} 收盘", '', '[打开本机交互页](决策.html) · [多周期行情](发现.html) · [候选证据](明日.html)', '',
              f"可查 {len(data['stocks']):,} 只主板股票。宽度统计按连续 61 个市场交易日有效的同一组股票计算。", '',
              '[趋势研究](趋势研究.html) · [模型研究与亏损复盘](决策.html#lab) · [完整研究报告](模型研究.md) · [自动运行核对](自动运行.md)', '']
    if world := data.get('world'):
        lines += ['## 海外收盘与沪深 300', '', world['summary'], '']
        for row in world['rows']:
            lines += [f"- {row['title']}　{row.get('take', '')}　{row['detail']}"]
        lines += ['', *world['gaps'], '', *world['sources'], '']
    if data.get('insights'):
        lines += ['## 综合研究', '']
        for key, report in data['insights'].items():
            lines.append(f"- [{report['label']}](决策.html#insights//{key}) · {report['title']}。{report.get('summary', '')}")
        lines.append('')
    if (sim := data.get('simulation')):
        p = sim['plan']
        status = sim['issue'] or sim.get('status') or (p['sealed'][:16].replace('T',' ') + ' 已封存' if p.get('sealed') else '预览，未封存')
        equity = f"{sim['equity']/100:,.2f} 元" if sim['equity'] is not None else '待核'
        trial = sim.get('trial')
        full = sim.get('rescreen')
        for current in ([full, trial] if full else [trial or p]):
            if current.get('version') != 2 or sim['issue']:
                continue
            title = '新版完整重筛' if current is full else '固定原名单试算'
            lines += ['## ' + (title + ' · 仅对照，不执行' if trial else '多因素模拟筛选'), '']
            by_code = {r['code']: r for r in current['rows']}
            single = current['single']
            if current is full:
                lines.append(f"榜外重新初筛，另补查 {full['added']} 只，资料截止 {data['day']}。")
            lines.append(f"复核 {len(by_code)} 只。只选一只：{by_code[single]['name'] if single else '无符合条件的新增仓位'}。")
            old = {r['code'] for r in p['rows'] if r.get('budget') and r['qty']}
            for code in sorted(old - by_code.keys()):
                lines.append(f"- {data['stocks'][code]['name']}（{code}）· 未进入新版榜外短名单。")
            for r in current['rows']:
                if not (r['qty'] and r.get('budget') or r['code'] in old):
                    continue
                e = r.get('entry')
                factors = (f"{e['stage']}，一手含费情景盈亏比 {e['ratio']:.2f}∶1，综合分 {e['score']:.2f}。" if e else '')
                qty = f" {r['qty']} 股" if r['qty'] else ''
                lines.append(f"- {r['name']}（{r['code']}）· {r['method']} · {r['action']}{qty}：{r['reason']}。{factors}")
            risk = current['risk']
            if risk.get('gross'):
                lines += [f"\n新增市值上限 {risk['gross']/100:,.2f} 元，含费预占 {risk['reserved']/100:,.2f} 元，"
                          f"组合仓位 {risk['weight']:.2f}%，压力损失 {risk['risk']/100:,.2f} 元。"]
            lines.append('')
            if current is not full:
                lines += ['盈亏比按开盘上沿买一手，比较波幅或回归情景和止损情景，扣双边费用。上方成交密集区限制情景价，不代表真实持仓成本或收益预测。', '']
        lines += [f"## D1 独立模拟 · {p['target'] or '日期待核'} · {status}", '',
                  f"{p['market']['label']}。{p['market']['note']}。新增后仓位上限 {p['market']['limit']}%。",
                  '、'.join(f'{k} {v} 只' for k,v in p['counts'].items()) + '。仅封存后在目标日开盘模拟一次。', '']
        a = sim['portfolio']
        if not sim['issue']:
            lines.append(a['label'] + '。')
        if 'remaining' in a:
            lines += [f"含费预占 {p['risk']['reserved']/100:,.2f} 元，剩余现金 {a['remaining']/100:,.2f} 元，"
                      f"预案仓位 {p['risk']['weight']:.2f}%。不预支卖款。",
                      f"跌 10% 情景下，原持仓压力损失 {a['current']/100:,.2f} 元，含预案 {p['risk']['risk']/100:,.2f} 元，"
                      f"限额 {a['limit']/100:,.2f} 元，{'超出限额' if a['headroom'] < 0 else '剩余额度'} {abs(a['headroom'])/100:,.2f} 元。"]
        if a['reasons']:
            lines.append('未新增的原因包括' + '、'.join(f'{reason}（{n} 只）' for reason, n in a['reasons']) + '。')
        lines.append('')
        for r in p['rows']:
            if not r['qty'] and not r.get('held'):
                continue
            condition = (f"开盘 {r['low']/100:.2f}–{r['high']/100:.2f} 元，预占 {r['budget']/100:.2f} 元，"
                         f"压力损失 {r['risk']/100:.2f} 元。" if r['qty'] and r.get('budget') else '')
            lines.append(f"- {r['name']}（{r['code']}）· {r['method']} · {r['action']}"
                         + (f" {r['qty']} 股" if r['qty'] else '') + f"：{r['reason']}。{condition}")
        lines += ['', '买入超区间或开盘涨停放弃，卖出遇开盘跌停顺延。收盘按成交价下方 7% 检查止损，次日才可卖出。',
                  f"模拟净值 {equity}，现金 {sim['account']['cash']/100:,.2f} 元，已结算 {sim['sessions']} 日，"
                  f"成交 {sim['fills']} 笔，费用 {sim['fees']/100:.2f} 元。{sim['pnl']}。[逐笔复核与未成交原因](决策.html#journal)。", '']
        if sim['history']:
            h = sim['history'][0]
            lines += [f"### {h['day']} 最近结算", '']
            if not h['trades']:
                lines += ['无模拟指令。', '']
            for t in h['trades']:
                r, q = h['original'].get(t['code']), h['review'][t['code']]
                condition = '原预案缺档或与结算不符，仅看账本'
                if r:
                    condition = (f"开盘区间 {r['low']/100:.2f}–{r['high']/100:.2f} 元" if r['low'] else '开盘卖出，跌停不成交')
                result = (f"模拟成交 {t['price']/100:.2f} 元，费用 {t['fee']/100:.2f} 元" if t.get('price') else '未成交：'+t['reason'])
                lines += [f"- {t['name']} · {t['action']} {t['qty']} 股 · {condition}。{result}。",
                          f"  - 四榜对照：{q['board']}。", f"  - {q['snapshots']}{q['close']}。{q['minutes']}。"]
            if h['trades']:
                lines += ['', '四榜条件不参与 D1 成交判定。采样间走势未知，缺档不补成交。', '']
    if b.get('n'):
        lines.extend(['| 连续样本 | 站上 MA20 | 其中 20 日仍跌 | 站上 MA60 | 收盘新高 / 新低 | 新高中榜外 |',
                      '|---:|---:|---:|---:|---:|---:|',
                      '| ' + ' | '.join(str(b[k]) if b.get(k) is not None else '—'
                                        for k in ('n', 'above20', 'fall20', 'above60')) +
                      f" | {b['high60']} / {b['low60']} | {b['out60'] if b.get('out60') is not None else '—'} |", ''])
    feed = data['feed']
    codes = data['candidates']
    lines += [f"四榜去重 {len(codes)} 只" + ('（名单完整性待核）' if not feed['complete'] else '') +
              f"。行情：{feed['quote'] or '未核'}，资金：{feed['flow'] or '未核'}。",
              f"财报摘要 {sum(c in feed['reports'] for c in codes)} 只，近七日公告已查 {sum(c in feed['news'] for c in codes)} 只。"
              if feed.get('updated') else '当日补充资料未到。', '',
              '新高与新低比较此前 60 日收盘，排除当日；均线位置和区间涨跌分别计算。', '',
              '公司资料按披露时点查看。研究记录、仓位试算、成交归因、方法验证和指数配置在交互页内使用。',
              '本文件不含浏览器里的持仓与真实交易。']
    if result := data.get('autoResearch'):
        lines += ['', '## 自动研究记录', '', f"覆盖候选与模拟持仓 {result['count']} 只，已核公告 {result['checked']} 只。"]
        if result.get('issue'):
            lines.append(result['issue'])
        lines.extend(f'缺{key} {value} 项。' for key, value in result['pending'].items())
        for name, items in result['groups'].items():
            lines += ['', f'### {name} · {len(items)} 项', '']
            if r := result['review'].get(name):
                change = '—' if r['mean'] is None else f"{r['mean']:+.2f}%"
                lines.append(f"上日 {r['total']} 只，仍入组 {r['same']} 只。{r['valid']} 只今日平均涨跌 {change}。")
            lines.extend(f"- {x['name']}（{x['code']}） {x['evidence']}。{x['risk']}" for x in items)
    return '\n'.join(lines) + '\n'
