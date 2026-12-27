"""主板发现的离线入口。行情在页面内，个人条件和关注只留在浏览器。"""
import json
from html import escape

from . import assets, web


def page(data):
    payload = json.dumps({k: v for k, v in data.items() if k not in ('desk', 'changes', 'candles')}, ensure_ascii=False,
                         allow_nan=False, separators=(',', ':')).replace('<', '\\u003c')
    details = (f'<script type="application/json" id="detail-changes" data-split>{web._json(data["changes"])}</script>'
               f'<script type="application/json" id="detail-candles">{web._json(data["candles"])}</script>')
    errors = ''.join(f'<p class="note">{escape(e)}</p>' for e in data['errors'])
    modes = ''.join(f'<label><input type="radio" name="view" value="{key}"'
                    f'{" checked" if key == "finder" else ""}><span>{name}</span></label>'
                    for key, name in [('finder', '主板筛选'), ('rotation', '行业轮动'), ('stock', '个股研究'), ('review', '反向复盘')])
    body = f'''<main class="wrap discover">
    <header class="top"><div><h1>主板发现</h1><p id="coverage" role="status">正在整理主板行情…</p></div>
    <label id="asof">研究日 <select id="day"></select></label></header>
    <noscript>需要启用 JavaScript 才能查看主板行情。</noscript>
    <div class="seg modes" role="group" aria-label="研究视图">{modes}</div>
    <p id="storage" role="status"></p>
    <details id="width-panel"><summary>市场宽度</summary><div id="width" aria-label="市场宽度"></div></details>
    <section id="finder" aria-label="主板筛选">
      <div id="conditions">
        <label>量价条件<select id="preset"><option value="setups">五类机会 · 趋势优先</option>
        <optgroup id="setup-options" label="分开查看"></optgroup>
        <option value="streak">五天连涨未封板</option><option value="all">全部主板</option>
        <optgroup label="趋势与分化"><option value="aligned">日周月同涨</option><option value="diverged">日周月分歧</option>
        <option value="new20">20 日收盘新高</option><option value="new60">60 日收盘新高</option>
        <option value="new120">120 日收盘新高</option><option value="new250">250 日收盘新高</option>
        <option value="cross">收盘越过盘中前高</option><option value="gentle">温和新高</option>
        <option value="retest">回踩守位</option><option value="repair">破位后修复</option><option value="stronger">相对同行转强</option>
        <option value="above">收在 MA20 上</option><option value="fall">MA20 上仍下跌</option><option value="split">MA20 上、MA60 下</option></optgroup>
        <option value="volume">放量上涨 · 量比 ≥ 1.5</option><option value="counter">逆行业上涨</option>
        <option value="unsealed">剔除涨停池</option></select></label>
        <div id="outside"></div><details id="refine"><summary>更多筛选</summary><div class="fields">
        <label>四榜记录<select id="list"><option value="">不限</option><option value="absent">近五日都未上榜</option>
        <option value="out">当日未上榜</option><option value="in">当日上榜</option></select></label>
        <label>所属行业<select id="ind"></select></label>
        <label>主力净额<select id="flow"><option value="">不限</option><option value="in">净流入</option><option value="out">净流出</option></select></label>
        <label>最低涨幅（%）<input type="number" step="any" id="min" placeholder="不限"></label>
        <label>最低量比<input type="number" min="0" step="any" id="ratio" placeholder="不限"></label>
        </div>
      <div class="actions"><button class="more pri" id="save">保存条件和样本</button>
        <button class="more" id="clear">重置条件</button><button class="link" id="saved-link" hidden></button></div>
        </details></div>
      <div id="found" aria-live="polite"></div>
      <div class="actions find-within"><input type="search" id="within" placeholder="在结果中查名称或代码" aria-label="在筛选结果中查名称或代码">
      <span id="visible-count" role="status"></span></div><div id="results"></div>
      <details id="tracking"><summary>后续表现与已存样本</summary><div id="saved"></div></details>
    </section>
    <section id="rotation" hidden aria-label="行业轮动">
      <div class="actions"><input type="search" id="sector" aria-label="搜索行业" placeholder="搜索行业">
      <label class="check"><input type="checkbox" id="exclude">剔除涨停</label>
      <label>区间 <select id="period"><option value="1">当日</option><option value="20">20 日</option>
      <option value="60">60 日</option><option value="120">120 日</option><option value="250">250 日</option></select></label>
      <label>排序 <select id="rank"><option value="diff">相对主板</option><option value="rate">上涨占比</option>
      <option value="delta">占比较上日</option><option value="zt">涨停家数</option><option value="n">样本数</option>
      <option value="inRate">净入占比</option></select></label></div>
      <p id="industry-note" class="note"></p><div id="sectors"></div>
    </section>
    <section id="stock" hidden aria-label="个股研究">
      <div class="actions"><input id="search" type="search" aria-label="搜索主板股票" placeholder="股票代码或名称" autocomplete="off">
      <button class="link" id="return" hidden></button></div>
      <div id="matches" aria-live="polite"></div><div id="watch"></div><div id="profile"></div>
    </section>
    <section id="review" hidden aria-label="反向复盘">
      <div class="fields"><label>起点收盘<select id="start"></select></label>
      <label>观察期<select id="horizon"><option value="1">后 1 日</option><option value="3" selected>后 3 日</option><option value="5">后 5 日</option></select></label>
      <label>累计涨幅至少<select id="threshold"><option value="3">3%</option><option value="5" selected>5%</option><option value="10">10%</option><option value="20">20%</option></select></label>
      <label>下方个股列表<select id="stage"><option value="">全部达标股</option><option>全程未上榜</option><option>后来上榜</option><option>起点在榜</option><option>名单不全</option></select></label></div>
      <div id="outcome" aria-live="polite"></div><div id="cases"></div><div id="contrast"></div>
    </section>
    {errors}
    <details id="method"><summary>数据与口径</summary>
      <p>交易日截至 {data['dates'][-1]}。最近 20 个交易日中，有收盘快照的日期可做全主板筛选。仅含沪深主板、有有效成交的正常名称股票。停牌、重复报价、ST、退市整理和 N/C 新股不进当日样本。行业缺失时使用本机行业表，历史归属可能与当时有差别。</p>
      <p>五天连涨未封板：连续五个市场交易日收盘高于昨收且低于按昨收算的涨停价。五日涨幅按五个交易日前的复权收盘计算。逆行业上涨指个股上涨、行业涨幅中位数为负。量比取当日快照。新浪与东财资金口径不同，仅作同日比较。</p>
      <p>五类机会要求至少 30 个有效交易日。各类独立核对，任一成立即列出；无一成立但有缺项的归入资料不足。趋势优先看近 5 日和 20 日涨幅均超过 1%、收盘高于 20 日均线且该线高于 5 日前。组内按代码排列，点表头可改排序。行业龙头按当日涨停池的行业简称比较，可能与补全的行业名有差别。横盘区间取起止在内 6 个复权收盘，按最高除以最低减一计算。</p>
      <p>宽度摘要用连续 61 日样本比较 MA20 和 MA60；分周期各取连续 N+1 个市场日。均线含研究日，方向为均线相对 5 个交易日前的涨跌。收盘新高、低比较此前 N 日收盘，盘中前高比较此前 20 日最高价，均不含研究日。严格越过须相对差超过 0.000001%，比较在显示舍入前完成。</p>
      <p>日线取本机成交记录，长历史用 BaoStock 起步日线，在同股重叠日核对收盘和昨收后对齐因子。未通过校验不跨段计算。周、月按已有交易日聚合。研究日按交易所休市表判断是否收周、收月，日历未覆盖时只在周五或自然月末确认当期完成。缺日不补价，未完成周期不计入已完成收盘。成交量用原始手数，除权前后可能不可比。</p>
      <p>个股相对强弱为个股涨幅减同窗口中位数，同行剔除自身，主板包含自身。行业映射来自本机当前分类时只作回看。ATR 是近 14 日真实波幅的简单平均，逐日取高低差、最高或最低与前收差绝对值中的最大值。</p>
      <p>日线变化按研究日复权价格计算。5、10、20 日均线依次降低为多头，依次升高为空头，其他为缠绕。比较上一个市场交易日，缺日不顺延；前低是前一交易日最低价。前 5 日均量和此前 20 日区间不含当日。未凑齐连续日线时对应项留空。关注和持仓标签取自当前浏览器，非历史持仓。</p>
      <p>四榜为首板、连板、回调与突破，跨榜按代码去重。缺名单或涨停池时不认定榜外。行业涨停数取存档池与有效成分交集，可能与按价格判断不同。行业强弱为行业涨幅中位数减同口径主板中位数，单位为百分点。</p>
      <p>后续表现与反向复盘使用起止日复权收盘价，未考虑成交限制和费用。缺数据不补零，未到期不计。反向复盘只描述事后现象，对照组按起点行业和涨跌方向匹配。保存的是本浏览器当时的条件与两组代码，历史筛选也可保存，不能视为事前验证。</p>
    </details></main><script type="application/json" id="discover-data">{payload}</script>{details}'''
    desk = data.get('desk') or {}
    script = ('window.desk={readOnlyJournal:true,read:(_, fallback)=>fallback,bookDates:'
              + web._json(desk.get('bookDates', [])) + ',day:' + web._json(desk.get('day')) + '};\n'
              + assets.text('journal.js') + '\n;\n')
    script += '\n'.join(assets.text(name) for name in ('daily-change.js', 'journal-core.js', 'personal-stocks.js',
                                                      'discover-research.js', 'discover-chart.js', 'discover.js'))
    return web._doc('主板发现', web.nav('发现') + body, script, assets.text('discover.css'))
