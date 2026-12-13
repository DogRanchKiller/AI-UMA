"""因子研究中心，内嵌汇总，不带个股、锁定文件或机器输入。"""
import json
from datetime import datetime
from html import escape

from . import assets

TOC = (('compare', '因子表现'), ('monitor', '失效监测'), ('market', '市场环境'), ('library', '因子库'),
       ('combos', '因子组合'), ('attribution', '人机归因'), ('method', '研究口径'))


def _seg(name, title, items, default):
    choices = ''.join(f'<label><input type="radio" name="{name}" value="{key}"'
                      f'{" checked" if default == key else ""}><span>{label}</span></label>' for key, label in items)
    return f'<div class="seg" role="group" aria-label="{title}">{choices}</div>'


def page(data, generated=None):
    from .web import _doc, nav

    generated = generated or datetime.now()
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':')).replace('<', '\\u003c')
    sources = _seg('sample', '研究样本', [('archive', '复盘存档'), ('history', '历史重建'), ('forward', '前向验证')], 'archive')
    horizon = _seg('horizon', '收益周期', [('day1', '次日'), ('d2', '第 2 天'), ('d3', '第 3 天')], 'd2')
    errors = ''.join(f'<p class="note">{escape(e)}</p>' for e in data['errors'])
    body = f'''<main class="wrap fac">
    <header class="top"><div><h1>因子研究中心</h1><p>沪深主板 · 同日同名单对照 · 仅供研究</p></div>
    <p class="meta"><a href="历史.html#duel" data-v="历史">返回历史</a>　{generated:%m-%d %H:%M} 更新</p></header>
    {errors}<noscript>需要启用 JavaScript 才能查看研究统计。</noscript>
    <section id="compare" aria-label="因子表现">
    <div class="fac-modes">{sources}{horizon}</div>
    <p id="scope" class="note"></p>
    <div class="fac-filters"><label>研究条件<select id="factor"></select></label>
    <label>所属名单<select id="group"></select></label></div>
    <div id="reading" aria-live="polite"></div><div id="distribution"></div></section>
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
