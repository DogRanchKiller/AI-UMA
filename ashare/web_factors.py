"""因子研究中心，内嵌汇总，不带个股、锁定文件或机器输入。"""
import json
import math
from datetime import date, datetime
from html import escape

import pandas as pd

from . import assets, paths

TOC = (('direction', '长期方向'), ('compare', '短线对照'), ('monitor', '失效监测'), ('market', '市场环境'), ('library', '因子库'),
       ('combos', '因子组合'), ('attribution', '人机归因'), ('method', '研究口径'))


def direction(day=None):
    """只读离线研究的成对三年结果，日期版不提前展示后续研究。"""
    folder = paths.DATA / 'research' / 'factor-study' / 'income'
    try:
        methods = ['红利加低波','上证红利ETF']
        stats = pd.read_csv(folder / 'returns.csv', usecols=['period','method','stress','last'])
        full = stats[(stats.period == '全期') & stats.method.isin(methods) & stats.stress.isin([1,2])]
        if len(full[['method','stress']].drop_duplicates()) != 4 or full['last'].nunique(dropna=False) != 1:
            return ''
        end = date.fromisoformat(full['last'].iloc[0]).isoformat()
        if day and day < end:
            return ''
        data = pd.read_csv(folder / 'rolling.csv', usecols=['method','stress','signal','first','last','net'])
        data = data[data.method.isin(methods) & data.stress.isin([1,2])].copy()
        for column in ('signal','first','last'):
            data[column] = pd.to_datetime(data[column],format='%Y-%m-%d')
        data['net'] = pd.to_numeric(data.net,errors='coerce')
        # 同一起投日还要有同一信号日和估值日，避免拼接不同批次的三年收益。
        valid = ((data.signal < data['first']) & (data['first'] < data['last']) & (data['last'] <= end)
                 & (data.signal.dt.to_period('M') + 36 == data['last'].dt.to_period('M')) & data.net.map(math.isfinite))
        pair = data[valid].pivot(index=['first','signal','last'],columns=['stress','method'],values='net').dropna()
        if pair.empty or pair.index.get_level_values('first').has_duplicates:
            return ''
        diff = pair[1,'红利加低波'] - pair[1,'上证红利ETF']
        stress = pair[2,'红利加低波'] - pair[2,'上证红利ETF']
    except (OSError, ValueError, KeyError, TypeError):
        return ''
    title = '红利＋低波动'
    if day:
        return (f'<div class="long-view"><span>长期研究</span><b>{title}</b>'
                '<a data-v="因子" data-shortcut="因子" hidden>查看依据</a></div>')
    return (f'<section id="direction" class="panel pad"><div class="fac-heading">长期观察方向'
            f'<span>回测截至 {escape(end)}</span></div><h2>{title}</h2>'
            '<p>优先观察股息率较高、近 60 日波动较小的公司，分散到五个行业。</p>'
            f'<p class="fac-evidence">本金 2 万元，持有三年。按 {len(pair)} 个不同月份分别起投，'
            f'<b>{diff.gt(0).sum()} 次</b>跑赢上证红利 ETF，费用加倍后为 <b>{stress.gt(0).sum()} 次</b>。</p>'
            f'<p class="note">三年收益差最低为 {diff.min()*100:+.2f} 个百分点。持有期重叠，仍需后续验证。</p>'
            '<details><summary>选股和调仓方法</summary><p>按过去一年已除息的税前股息率和近 60 个交易日的低波动排名，各占一半。'
            '只比较有正派息记录和已披露年报 ROE 的合格主板股票。依次选取五个不同行业各一只，每季调仓，次日开盘按整手交易。'
            '股票权益用除权差额估算，财报可能经过修订。</p></details></section>')


def _seg(name, title, items, default):
    choices = ''.join(f'<label><input type="radio" name="{name}" value="{key}"'
                      f'{" checked" if default == key else ""}><span>{label}</span></label>' for key, label in items)
    return f'<div class="seg" role="group" aria-label="{title}">{choices}</div>'


def shared(page):
    """从现有页剔除个人归因，不重算或重新登记因子。"""
    head, marker, rest = page.partition('<script id="factor-data" type="application/json">')
    if not marker:
        if 'id="factor-data"' in page:
            raise ValueError('因子数据格式不符，暂缓共享')
        return page
    raw, end, tail = rest.partition('</script>')
    data = json.loads(raw)
    data.pop('match', None)
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':')).replace('<', '\\u003c')
    return head + marker + payload + end + tail


def page(data, generated=None):
    from .web import _doc, nav

    generated = generated or datetime.now()
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':')).replace('<', '\\u003c')
    sources = _seg('sample', '研究样本', [('archive', '复盘存档'), ('history', '历史重建'), ('forward', '前向验证')], 'archive')
    horizon = _seg('horizon', '收益周期', [('day1', '次日'), ('d2', '第 2 天'), ('d3', '第 3 天')], 'd2')
    errors = ''.join(f'<p class="note">{escape(e)}</p>' for e in data['errors'])
    body = f'''<main class="wrap fac">
    <header class="top"><div><h1>因子研究</h1></div>
    <p class="meta"><a href="历史.html#duel" data-v="历史">返回历史</a>　{generated:%m-%d %H:%M} 更新</p></header>
    {errors}<noscript>需要启用 JavaScript 才能查看研究统计。</noscript>
    {direction()}
    <section id="compare" aria-label="因子表现"><h2>短线对照<small>同一天、同一张名单</small></h2>
    <div class="fac-modes">{sources}{horizon}</div>
    <p id="scope" class="note"></p>
    <div class="fac-filters"><label>研究条件<select id="factor"></select></label>
    <label>所属名单<select id="group"></select></label></div>
    <div id="reading" aria-live="polite"></div>
    <details id="fac-detail"><summary>查看样本和收益分布</summary><div id="distribution"></div></details></section>
    <section id="monitor"><h2>失效监测<small id="trend-label"></small></h2><div id="trend-body"></div></section>
    <section id="market"><h2>市场环境<small>信号当天收盘情绪</small></h2><div id="moods"></div></section>
    <section id="library"><h2>因子库<small>单项条件 · 按研究顺序</small></h2><div id="singles"></div></section>
    <section id="combos"><h2>因子组合<small>固定组合 · 所有条件同时成立</small></h2><div id="sets"></div></section>
    <section id="attribution"><h2>人机选股归因<small>仅已揭晓的真实记录</small></h2><div id="match"></div></section>
    <section id="method"><h2>研究口径<small>版本 {data['version']} · {data['at'][:10]} 登记</small></h2>
    <details><summary>同日差值和个股统计为什么不同？</summary>
    <p>差值按同一天、同一张名单配对。两边都要有已知结果，先在组内等权，再对当天可比的名单等权，最后按天等权。缺数不归入对照组。正值表示符合组平均收益较高，两组也可能都亏损。</p>
    <p>个股统计按有结果的股次等权，含未配对的股次。胜率是正收益股次占比。开盘涨停留现金计 0，次日停牌、未到期、缺行情或尚未卖出留空；收盘封跌停顺延到能卖出的开盘。次日是开盘到收盘的浮盈，未扣费；第 2、3 天从次日开盘算起，扣 0.3%。</p></details>
    <details><summary>三份样本分别来自哪里？</summary>
    <p>复盘存档取每日四张名单及跟踪账，含补档。跨榜按连板、首板、回调、突破去重。新浪资金只作当天比较，不能和东财拼接。次日竞价仅供事后观察。</p>
    <p>历史重建按登记前的本机日线重算形态和情绪，上市至少 30 个交易日，匹配同花顺当日封板和概念。仅能剔除当日可识别的 ST，早年名称不全。开板次数空白保留缺数。历史重建与复盘存档有日期重叠，不能相加。</p>
    <p>前向验证只纳入 {data['through']} 之后、收盘至下个工作日 09:15 前首次登记的条件和情绪。事后补档不追录，竞价不参加；以后按跟踪账补收益。条件或算法版本变化后重新登记。</p></details>
    <details><summary>什么时候标记转弱？</summary>
    <p>最近 20 日和之前 40 日至少各有 10 和 20 个可比日，才比较两段差值是否转负。20、60、120 日窗口相互重叠，按市场交易日截取，缺数据不往前补。全期不足 {data['minDays']} 个可比日标为样本少。多项对照可能偶然出现好结果，这些标记不表示统计显著，也不参与选股。</p></details></section>
    </main><script id="factor-data" type="application/json">{payload}</script>'''
    return _doc('因子研究中心', nav('因子', toc=TOC) + body, assets.text('factors.js'), assets.text('factors.css'))
