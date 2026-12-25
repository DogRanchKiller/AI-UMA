"""本机后台条件回看，独立于线上打包。"""
import json

from . import assets, paths, radar, web
from .daily import _write_text


def recent(root):
    days = []
    for path in sorted(root.glob('????-??-??/radar.json'), reverse=True)[:5]:
        item = json.loads(path.read_bytes())
        if item['day'] == path.parent.name:
            days.append(item)
    return days


def write(root):
    days = recent(root)
    if not days:
        return
    data = json.dumps(dict(days=days, kinds=radar.KINDS), ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c')
    body = '''<main class="wrap discover radar"><header class="top"><div><h1>盘中条件跟踪</h1>
    <p id="as-at"></p></div><label>回看日期 <select id="date"></select></label></header>
    <a class="link" id="inbox" href="消息中心.html">消息中心</a>
    <div id="coverage"></div><details><summary>覆盖缺口与核对口径</summary><p id="rounds"></p><p id="gaps"></p>
    <p>固定名单含当天后台计划的四榜和追加代码。轮巡按本机主板资料表分批，过滤 ST 等名称。已见按日内至少一次有效报价计，非同时行情。缺档和午休后重新观察，不能推断两次报价之间的走势。</p>
    <p>用腾讯现价代替当日收盘试算，前高取此前 20 日最高价，量为累计手数与前五日全天均量之比。稳步上涨要求五日至少四涨、5 日及 20 日涨幅为正且站上走高的 20 日线。放量突破要求越过前高且量达 1.5 倍。连板线索只认昨日行业最高板（含并列）今日再封，今日排名等收盘池核实。</p>
    <p>横盘要求五日涨跌在 ±1% 内、区间不超过 3%，且午间净入。回流要求中期走强，昨较此前四日最高收盘回落至少 4%，今上涨，昨收至午间东财净额由负转正。午间资金只在午后读到该档之后使用。</p>
    <p>三种时机仅列量价线索。回调看缩量回踩收回 10 日线且守住昨低；突破看放量过前高；中继看 5 日涨、均线多头、守住 5 日线且量不低于均量。回调和中继还须 20 日涨且站上 20 日线。收盘资金、空间与风险另看个股分析。首次观察后 1–3 日复权表现见本机 data/minute/radar-events.csv，日终核对时更新。</p></details>
    <div class="actions"><label>范围 <select id="scope"><option value="events">有变化</option><option value="outside">固定名单外有变化</option><option value="now">最近符合</option><option value="lost">曾失效</option><option value="missed">缺档或未采样</option><option value="gap">待核或未见</option><option value="all">全部主板</option></select></label>
    <label>条件 <select id="kind"><option value="">全部条件</option></select></label>
    <input type="search" id="query" placeholder="搜索名称或代码" aria-label="搜索名称或代码"></div>
    <p class="note" id="count" role="status"></p><div id="changes"></div><button id="more" class="more" hidden>查看更多</button>
    </main><script type="application/json" id="radar-data">''' + data + '</script>'
    css = assets.text('discover.css') + '''
    .radar details{border-top:1px solid var(--line);padding:4px 0;margin:0;font-size:14px;overflow-wrap:anywhere}
    .radar summary{cursor:pointer;padding:10px 0;line-height:1.6;color:var(--accent)}
    .radar summary span{color:var(--text);font-weight:500}.radar summary small{display:block;color:var(--text2);font-size:13px}
    .radar details p{margin:6px 0 12px;line-height:1.65}.radar details a{display:inline-block;padding:8px 0}
    .radar #inbox{display:inline-flex;align-items:center;min-height:44px;font-size:15px}
    .radar .metrics{margin:4px 0 8px}.radar #coverage p{font-size:14px;margin:12px 0}
    .radar #coverage .metrics{grid-template-columns:repeat(4,minmax(0,1fr));font-size:12px}
    .radar .actions label{min-width:0}.radar #changes details{scroll-margin-top:64px}
    @media(max-width:640px){.radar .actions{display:grid;grid-template-columns:2fr 3fr}.radar .actions select{width:100%}.radar .actions input{grid-column:1/-1}}
    '''
    _write_text(web._doc('盘中条件跟踪', web.nav('盘中跟踪') + body, assets.text('radar.js'), css), paths.REPORTS/'盘中跟踪.html')
    from . import messages
    messages.write(days)
    if paths.private_jobs() and not paths.core_only() and root == paths.DATA/'minute':
        from . import dialogue
        dialogue.refresh(days)
