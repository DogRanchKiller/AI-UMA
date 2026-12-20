"""本机专项研究，按日期内联可公开给页面的业务字段。"""
import re
from time import perf_counter

from . import (assets, study_candle, study_chat, study_customer, study_data, study_flow, study_lab,
               study_models, study_news, study_stock, study_trace, study_trend,
               study_value, study_window, web)


TOPICS = {
    'stock': ('个股档案', study_stock), 'flow': ('行业资金', study_flow),
    'candle': ('K 线与关键价', study_candle), 'trend': ('趋势波段', study_trend),
    'news': ('公告与修订', study_news), 'value': ('盈利与估值', study_value),
    'trace': ('当日研究记录', study_trace), 'window': ('提醒与操作窗口', study_window),
    'lab': ('研究课题', study_lab), 'models': ('模型复核', study_models),
    'data': ('数据核验', study_data), 'chat': ('本机问答', study_chat),
    'customer': ('共同客户风险', study_customer),
}


def project(key, report):
    rows = []
    for index, row in enumerate(report['rows']):
        entry = dict(title=row['title'], detail=row['detail'])
        if 'code' in row:
            entry['code'] = row['code']
        if key == 'chat':
            entry['name'] = row['name']
            for field in ('close', 'pct', 'net'):
                entry[field] = row.get(field)
        if key == 'flow':
            entry['members'] = row['members']
        if key == 'news':
            entry['current'] = index < report.get('documents', 0)
            if row.get('url'):
                entry['url'] = row['url']
        rows.append(entry)
    return dict(label=TOPICS[key][0], summary=report['summary'], rows=rows,
                gaps=report['gaps'], sources=report['sources'])


def page(days):
    body = '''<main class="wrap research study">
<header class="top"><h1>专项研究</h1><a id="back-research" href="AI研究.html">返回每日研究</a></header>
<a href="AI进化中心.html">AI 进化中心 · 日报、任务与策略 ›</a>
<div id="dates" role="group" aria-label="研究日期"></div>
<div id="panes" role="group" aria-label="研究栏目">
<button data-pane="market">个股与行业</button><button data-pane="audit">研究与核验</button><button data-pane="ask">本机问答</button></div>
<div id="lookup"><input type="search" id="query" autocomplete="off" aria-label="查股票、行业或公告" placeholder="查股票、行业或公告"></div>
<p id="scope" role="status"></p>
<div id="tools">
<details id="compare"><summary>两股对照与换股试算</summary>
<form id="pair-form" autocomplete="off">
<div class="fields"><label>原股<input name="first" required placeholder="名称或代码"></label>
<label>对照股<input name="second" required placeholder="名称或代码"></label></div>
<button>比较当日资料</button></form>
<div id="pair-answer" role="status"></div>
<details id="switch" hidden><summary>多笔换股与隔夜风险</summary>
<form id="switch-form" autocomplete="off">
<p id="switch-pair"></p>
<p class="sub">填成交和冻结已入账后的可用余额。仅在本页试算，换股或切日清空。</p>
<button type="button" id="switch-example">填入假设示例</button>
<div class="fields"><label>已核可用余额（元）<input name="cash" required inputmode="decimal"></label>
<label>换股前原股老仓（股）<input name="qty" required inputmode="numeric"></label></div>
<label>委托代号、买卖、股数、限价、状态<textarea name="orders" rows="3" required placeholder="S 卖 300 10 部分成交&#10;B 买 200 12 已撤"></textarea></label>
<p class="sub">卖原股，买对照股。状态填已挂单、部分成交、撤单中、已撤、全部成交或未知。</p>
<label>委托代号、成交代号、股数、单价、费用<textarea name="events" rows="3" placeholder="S A 100 10 5.51&#10;B C 100 12 5.01"></textarea></label>
<p class="sub">每笔一行，空格分隔，金额用元。重复回报沿用同一代号，费用按成交分摊。无成交时留空。</p>
<div class="fields"><label>原股当日另加（股）<input name="today" inputmode="numeric" placeholder="未加填 0"></label>
<label>假设次日低开（%）<input name="drop" inputmode="decimal"></label>
<label>原股保护价（元）<input name="protect" inputmode="decimal"></label>
<label>假设保护价成交（股）<input name="exit" inputmode="numeric" placeholder="卖不出填 0"></label></div>
<button>核对并试算</button> <button type="reset">清空试算</button>
<div id="switch-result" role="status"></div></form></details>
<form id="stress" hidden autocomplete="off">
<p class="sub">按所选日收盘价做情景试算。两股视为同受一个风险影响，可分别输入跌幅。金额单位为元，空白表示待核。仅临时使用，不写入账本。</p>
<div class="fields">
<label>已核可用现金<input name="cash" inputmode="decimal" placeholder="扣除委托及预留后"></label>
<label>原股剩余总股数<input name="qty" inputmode="numeric"></label>
<label>其中当日买入股数<input name="today" inputmode="numeric"></label>
<label>其中待卖冻结股数<input name="pending" inputmode="numeric"></label>
<label>假设再卖出股数（选填）<input name="sale" inputmode="numeric" placeholder="仅从可卖老仓扣除"></label>
<label>原股假设跌幅（%）<input name="dropA" inputmode="decimal"></label>
<label>对照股假设跌幅（%）<input name="dropB" inputmode="decimal"></label></div>
<p class="sub">部分卖出后，现金只填已确认的可用余额。原股可卖数按 T+1 和待卖占用计算，未成交的卖款暂不计入。</p>
<button>试算一手与共同下跌</button><div id="stress-result" role="status"></div></form>
<details id="feedback" hidden><summary>调整本次复核顺序</summary>
<p class="sub">只影响本次对照。切日或更换股票即清空，持仓风险仍需复核。成交状态待核。</p>
<form id="feedback-form" autocomplete="off">
<div class="fields"><label>目前时间安排<select name="availability"><option>未反馈</option><option>忙碌</option><option>有空</option></select></label>
<label>本次有效时长<select name="minutes"><option value="5">5 分钟</option><option value="15">15 分钟</option><option value="60">1 小时</option></select></label></div>
<label>这次换入对照股的机会<select name="decision"><option>未反馈</option><option>主动放弃</option></select></label>
<button>确认或更正</button><button type="reset">忘记本次反馈</button></form><p id="feedback-state" role="status"></p></details>
</details>
<details id="check-orders"><summary>核对同一笔买单的成交与撤单</summary>
<form id="reconcile" autocomplete="off"><p class="sub">仅核对一笔委托，成交编号用本次临时代号。同一成交用相同代号，各行费用按实际分摊填写。不会写入账本。</p>
<div class="fields"><label>原委托股数<input name="qty" required inputmode="numeric"></label>
<label>最新状态<select name="stage"><option>未知</option><option>已挂单</option><option>部分成交</option><option>撤单中</option><option>已撤</option><option>全部成交</option></select></label></div>
<label>成交代号、股数、单价、费用（每笔一行，空格分隔）<textarea name="events" rows="3" placeholder="例如 A 100 12.50 5.01"></textarea></label>
<button>核对成交</button><div id="order-result" role="status"></div></form></details>
<details id="customer"><summary>共同客户风险</summary><div id="customer-report"></div></details>
</div>
<div id="studies"></div>
<section class="panel" id="ask-panel" hidden>
<h2>本机问答 <small>按当日资料检索</small></h2>
<p id="subject"></p>
<form id="study-ask"><input id="question" aria-label="输入股票或追问" placeholder="如 科森科技和魅视科技的资金" autocomplete="off" required><button>查询</button></form>
<div id="shortcuts"></div><div id="answer" aria-live="polite"></div>
<details><summary>管理本机偏好</summary>
<label>默认查询内容 <select id="preference"></select></label>
<button id="save-pref">确认并保存</button><button id="forget-pref">忘记偏好</button>
<p id="preference-state" role="status"></p></details><div id="chat-source"></div></section></main>'''
    records = []
    for day, item in days.items():
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
            raise ValueError('研究日期无效')
        start = perf_counter()
        report = {key: project(key, module.build(day, item) if key == 'trace' else module.build(day))
                  for key, (_, module) in TOPICS.items()}
        counts = {k: len(v['rows']) for k, v in report.items()}
        payload = web._json(report)
        print(day, counts, f'{perf_counter()-start:.1f}s', f'{len(payload.encode())/1e6:.2f} MB', flush=True)
        records.append(f'<script type="application/json" data-date="{day}" data-count="{counts["chat"]}">{payload}</script>')
    script = '\n;'.join(assets.text(name) for name in (
        'trade-cost.js', 'study-orders.js', 'study-pair.js', 'study-switch.js', 'study-night.js', 'study.js'))
    return web._doc('专项研究', web.nav('') + body + ''.join(records), script,
                    assets.text('research.css') + assets.text('study.css'))


if __name__ == '__main__':
    from . import web_research
    web_research.write(studies=True)
