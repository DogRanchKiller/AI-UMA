"""根据结算账本生成模拟账户页（本机和线上都有，线上和其他栏目一样加密）。"""
from __future__ import annotations

import csv
import json
import math
from datetime import datetime, timedelta, timezone

from . import paths

BJ = timezone(timedelta(hours=8))

PAPER_TOC = (('p-now', '账户'), ('p-curve', '资金曲线'), ('p-rank', '前 5 榜'), ('p-pos', '当前持仓'), ('p-trades', '每一笔'),
             ('p-orders', '下单记录'), ('p-rules', '规矩和判定'))
PAPER_NOTE = ('模拟账户，没有真钱，没有通过检验，不是买卖建议。只用日线结算：盘中先后看不出来时按不利的一边算，'
              '没有盘口排队和滑点，真实成交可能更差，也可能更好。')


def _yuan(v, sign=False) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return '—'
    return f'{v:+,.0f}' if sign else f'{v:,.0f}'


def _px(v) -> str:
    return '—' if v is None else f'{v:.2f}'


def _last(xs):
    xs = [x for x in (xs or []) if x is not None]
    return xs[-1] if xs else None


def _paper_curve(L: dict) -> str:
    """agent、副对照、沪深 300 三条线，随机替身画 5%–95% 的带和中位数；横轴是交易日。"""
    days = L.get('days') or []
    if not days:
        return '<p class="empty">还没有结算过的交易日。第一张单的目标日收盘以后才有曲线。</p>'
    cap = (L.get('account') or {}).get('capital', 20000)
    sh = L.get('shadow') or {}
    series = {'agent': (L.get('agent') or {}).get('equity'), 'mirror': (L.get('mirror') or {}).get('equity'),
              'hs300': L.get('hs300'), 'p50': sh.get('p50')}
    vals = [cap] + [v for s in (*series.values(), sh.get('p5'), sh.get('p95')) for v in (s or []) if v is not None]
    lo, hi = min(vals), max(vals)
    pad = max((hi - lo) * .08, cap * .005)
    lo, hi = lo - pad, hi + pad
    # 线和带画在拉伸的 SVG 里（线宽不随拉伸变），刻度用 HTML 字，窄屏上也看得清
    W, H = 1000, 300
    n = len(days)

    def x(i):
        return W * (i / (n - 1) if n > 1 else .5)

    def y(v):
        return H * (hi - v) / (hi - lo)

    def pts(s):
        p = [(x(i), y(v)) for i, v in enumerate(s or []) if v is not None]
        if len(p) == 1:
            p = [(p[0][0] - 40, p[0][1]), (p[0][0] + 40, p[0][1])]
        return ' '.join(f'{a:.1f},{b:.1f}' for a, b in p)
    g = [f'<line class="base" x1="0" x2="{W}" y1="{y(cap):.1f}" y2="{y(cap):.1f}"/>']
    p5, p95 = sh.get('p5') or [], sh.get('p95') or []
    if p5 and p95 and n > 1:
        band = [f'{x(i):.1f},{y(v):.1f}' for i, v in enumerate(p95)] + [f'{x(i):.1f},{y(v):.1f}' for i, v in reversed(list(enumerate(p5)))]
        g.append(f'<polygon class="band" points="{" ".join(band)}"/>')
    for key in ('p50', 'hs300', 'mirror', 'agent'):
        s = series[key] or []
        # 缺值的日子断开画，不把前后两天直接连成一条线
        runs, run = [], []
        for i, v in enumerate(s):
            if v is None:
                runs, run = runs + [run] * bool(run), []
            else:
                run.append((i, v))
        runs += [run] * bool(run)
        for seg in runs:
            if len(runs) == 1 and len(seg) == len(s):
                g.append(f'<polyline class="{key}" points="{pts(s)}"/>')
            else:
                p = ' '.join(f'{x(i):.1f},{y(v):.1f}' for i, v in seg)
                if len(seg) == 1:
                    (i, v), = seg
                    p = f'{x(i) - 6:.1f},{y(v):.1f} {x(i) + 6:.1f},{y(v):.1f}'
                g.append(f'<polyline class="{key}" points="{p}"/>')
    ticks = ''.join(f'<span class="ya {c}" style="top:{y(v) / H * 100:.1f}%">{_yuan(v)}</span>'
                    for v, c in ((hi, 't'), (cap, ''), (lo, 'b')) if v == cap or abs(y(v) - y(cap)) > H * .12)
    xs = f'<span>{days[0][5:]}</span>' + (f'<span>{days[-1][5:]}</span>' if n > 1 else '')
    legend = ('<i class="agent"></i>agent 账户<i class="mirror"></i>同样的票、机械卖法<i class="p50"></i>随机替身中位数'
              '<i class="band"></i>随机替身 5%–95%' + ('<i class="hs300"></i>沪深 300（价格指数，背景）' if series['hs300'] else ''))
    return (f'<div class="panel pad pchart"><div class="pplot"><svg viewBox="0 0 {W} {H}" preserveAspectRatio="none" '
            f'role="img" aria-label="模拟账户资金曲线">{"".join(g)}</svg>{ticks}</div>'
            f'<p class="xa{" one" if n == 1 else ""}">{xs}</p><p class="legend">{legend}</p></div>'
            '<p class="note">5%–95% 的带是 200 个随机替身的分布，不是未来收益的范围。'
            + ('沪深 300 这次没取到。' if not series['hs300'] else '') + '</p>')


def _hs_asof(L: dict) -> str:
    """最后一个结算日沪深 300 缺值时，说明显示的是哪天的数。"""
    hs, days = L.get('hs300') or [], L.get('days') or []
    if not hs or hs[-1] is not None or len(hs) != len(days):
        return ''
    last = max((i for i, v in enumerate(hs) if v is not None), default=None)
    return f'；{days[-1][5:]} 缺，这是 {days[last][5:]} 的' if last is not None else ''


def _paper_kpis(L: dict) -> str:
    from .web import _e, _sign

    cap = (L.get('account') or {}).get('capital', 20000)
    ag = L.get('agent') or {}
    eq, cash = _last(ag.get('equity')), _last(ag.get('cash'))
    v = L.get('verdict') or {}
    va, vr = v.get('account') or {}, v.get('ranking') or {}
    mirror, hs = _last((L.get('mirror') or {}).get('equity')), _last(L.get('hs300'))
    total = len((L.get('shadow') or {}).get('final') or [])
    lo, hi, est = va.get('k_min'), va.get('k_max'), va.get('k_est')
    if not L.get('days'):
        # 一天都没结算时 200 个替身和 A1 都还是本金，「200 / 200 不低于它」是平手，不是输
        k, k_note = '—', '还没有结算日，大家都还是本金'
    elif lo is not None:
        k, k_note = (f'{lo}' if lo == hi else f'{lo}–{hi}'), '有待核的替身时给区间' if lo != hi else '名次只作描述，不是检验'
    else:
        k, k_note = ('—', '还没结算') if est is None else (f'约 {est}', 'A1 有待核，按暂估净值数的，名次定不了')

    def kpi(label, big, small, cls=''):
        return f'<div class="kpi"><span class="k">{label}</span><b class="{cls}">{big}</b><small>{small}</small></div>'
    ret = None if eq is None else eq - cap
    mean, t = vr.get('mean'), vr.get('t')
    n, end = len(L.get('days') or []), (L.get('account') or {}).get('end_n', 120)
    items = [
        kpi('总资产', _yuan(eq if eq is not None else cap), f'本金 {_yuan(cap)}，' + (f'盈亏 {_yuan(ret, True)}' if ret is not None else '还没结算')
            + f'<br>现金 {_yuan(cash if cash is not None else cap)}，持仓 {len(ag.get("positions") or [])} / 2 只', _sign(ret)),
        kpi('前 5 榜比同晚名单', '—' if mean is None else f'{mean:+.2f}<small class="of"> 点/只</small>',
            ('t 算不出' if t is None else f't = {t:.2f}，要大于 {vr["t_crit"]:.2f}' if vr.get('t_crit') else f't = {t:.2f}')
            + f'，{vr.get("valid", 0)} 晚有效、{vr.get("missing", 0)} 晚缺榜', _sign(mean)),
        kpi('随机替身里不低于它的', k if k == '—' else f'{k}<small class="of"> / {total}</small>', k_note),
        kpi('进度', f'{n}<small class="of"> / {end} 天</small>', f'完整买卖 {va.get("round_trips", 0)} 笔'),
        kpi('同样的票、机械卖法', _yuan(mirror), '盈亏 ' + (_yuan(mirror - cap, True) if mirror is not None else '—'),
            _sign(None if mirror is None else mirror - cap)),
        kpi('沪深 300 同期', _yuan(hs), ('折成 2 万本金，只作背景' + _hs_asof(L)) if hs is not None else '没取到或还没开始',
            _sign(None if hs is None else hs - cap)),
    ]
    lines = [t for t in (va.get('text'), vr.get('text') and '挑票：' + vr['text']) if t] or ['还没开始。']
    if not n:
        # 判词里的替身名次在第 0 天只是大家同起点，页面上不提，免得读成输给全部替身
        lines = [f'还没有结算日（已结算 0 / {end} 天）：第一张单的目标日收盘以后才有结果。'
                 + (f'{L["blocked"]["day"]} 起未核：{L["blocked"]["reason"]}。' if L.get('blocked') else '')]
    return ('<div class="panel hero">' + ''.join(f'<p class="verdict">{_e(t)}</p>' for t in lines)
            + f'<div class="kpis">{"".join(items)}</div></div>')


def _paper_rank(R: dict, rule: dict | None = None) -> str:
    """前 5 榜：每晚榜内平均减同晚名单平均（百分点），画累计和，下面列最近 10 晚。rule 是登记的 ranking。"""
    from .web import _e, _md, _signed

    series = R.get('series') or []
    if not series:
        return '<p class="empty">还没有结算过的晚。</p>'
    run, pts = 0.0, []
    for s in series:
        run += s.get('score') or 0
        pts.append(run)
    lo, hi = min(0, *pts), max(0, *pts)
    pad = max((hi - lo) * .1, .5)
    lo, hi = lo - pad, hi + pad
    W, H, n = 1000, 160, len(pts)

    def xy(i, v):
        return f'{W * (i / (n - 1) if n > 1 else .5):.1f},{H * (hi - v) / (hi - lo):.1f}'
    line = ' '.join(xy(i, v) for i, v in enumerate(pts)) if n > 1 else f'{W/2-40:.1f},{H*(hi-pts[0])/(hi-lo):.1f} {W/2+40:.1f},{H*(hi-pts[0])/(hi-lo):.1f}'
    zero = H * hi / (hi - lo)
    chart = (f'<div class="panel pad pchart"><div class="pplot short"><svg viewBox="0 0 {W} {H}" preserveAspectRatio="none" role="img" '
             f'aria-label="前 5 榜累计超额"><line class="base" x1="0" x2="{W}" y1="{zero:.1f}" y2="{zero:.1f}"/>'
             f'<polyline class="agent" points="{line}"/></svg>'
             f'<span class="ya t" style="top:0">{hi:+.1f}</span><span class="ya" style="top:{zero / H * 100:.1f}%">0</span>'
             f'<span class="ya b" style="top:100%">{lo:+.1f}</span></div>'
             f'<p class="xa{" one" if n == 1 else ""}"><span>{_e(series[0].get("signal_day", "")[5:])}</span>'
             + (f'<span>{_e(series[-1].get("signal_day", "")[5:])}</span>' if n > 1 else '') + '</p>'
             '<p class="legend"><i class="agent"></i>每晚超额的累计和（百分点）</p></div>')
    label = {'valid': '有效', 'missing': '缺榜', 'empty': '名单空'}
    rule = rule or {}
    n = rule.get('n', 5)

    def pct(v):
        return '—' if v is None else f'{v:+.2f}'
    rows = ''.join(
        f'<tr><td class="name">{_md(s["signal_day"]) if s.get("signal_day") else "—"}</td>'
        f'<td class="c"><span class="st {"ok" if s.get("status") == "valid" else "err"}">{label.get(s.get("status"), "—")}</span></td>'
        f'<td>{"—" if s.get("M") is None else s["M"]}</td><td>{pct(s.get("top_mean"))}</td><td>{pct(s.get("pool_mean"))}</td>'
        f'<td>{_signed(s.get("score"), lambda v: f"{v:+.2f}") if s.get("score") is not None else "—"}</td>'
        f'<td class="ind">{_rank_note(s, n)}</td></tr>'
        for s in reversed(series[-10:]))
    # 覆盖率写分子分母和两位小数：整数百分数会把 89.92% 显示成 90%，和「不足 90%，不下结论」对不上。
    # 分母和 paper._rank_verdict 一样：不算名单空的晚，名单不多于 5 只的晚也不算
    need, cov = rule.get('coverage_min', .9), R.get('coverage')
    eligible = [s for s in series if s.get('status') != 'empty' and (s.get('M') is None or s['M'] > n)]
    share = '—' if cov is None else (f'{sum(s.get("status") == "valid" for s in eligible)} / {len(eligible)}'
                                     f'（{cov:.2%}' + (f'，未达 {need:.0%}' if cov < need else '') + '）')
    facts = (f'计入 {R.get("counted", 0)} 晚：有效 {R.get("valid", 0)}、缺榜 {R.get("missing", 0)}（记 0 分）、'
             f'名单空 {R.get("empty", 0)}（不计入）、待核 {R.get("undetermined", 0)}；'
             f'覆盖 {share}，不到 {need:.0%} 不下结论。')
    alt = R.get('alt') or {}
    if alt.get('mean') is not None:
        facts += f'剔除待核晚：每只 {alt["mean"]:+.2f} 点' + (f'，t = {alt["t"]:.2f}' if alt.get('t') is not None else '') + '（只作参考）。'
    return (chart + f'<p class="note">{_e(facts)}</p>'
            '<div class="tbl"><table><thead><tr><th class="name">信号日</th><th class="c">状态</th><th>名单只数</th>'
            '<th>榜内平均</th><th>名单平均</th><th>超额</th><th class="ind">备注</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>'
            '<p class="note">每晚 agent 报 5 只最看好的票，不占资金。每只按 1 万元在目标日开盘买、跌破买价 7% 止损、最多拿 3 天，'
            '和同晚名单每只同样做法的平均比。单位是百分点。测的是挑票，不是账户的钱。</p>')


def _valuation(ps: list, cash, equity, fees, last_day) -> str:
    """总资产怎么来的：现金 + 持仓按最后收盘的市值 − 假如按这个价卖掉的费用。只读账本、用账户登记的费率重算一遍核对，
    不是已经卖出，也不再扣一次钱；核不平就写出来，不拿差额冒充费用。"""
    from . import paper
    from .web import _e

    if cash is None or equity is None or not fees or any(p.get('last_close') is None for p in ps):
        return '<p class="note">估值拆分不可核（账本里缺现金、总资产、费率或持仓的最后收盘价）。</p>'
    value = sum(round(p['shares'] * p['last_close'], 2) for p in ps)
    fee = sum(float(paper._fee(round(p['shares'] * p['last_close'], 2), fees, True)) for p in ps)
    old = sorted({p['last_day'] for p in ps if p.get('last_day') and last_day and p['last_day'] < last_day})
    gap = round(cash + value - fee - equity, 2)
    text = (f'总资产 {equity:,.2f} 元 = 现金 {cash:,.2f} + 持仓按最后收盘 {value:,.2f} − 假如按这个价卖掉的费用 {fee:,.2f}。'
            '这是估值，不是已经卖出。')
    if old:
        text += f'有持仓沿用 {"、".join(old)} 的收盘价（之后没取到行情）。'
    if abs(gap) >= .01:
        text += f'按账户费率重算差 {gap:+,.2f} 元，待核。'
    return f'<p class="note">{_e(text)}</p>'


def _rank_note(s: dict, n: int) -> str:
    notes = ['待核'] if s.get('undetermined') else []
    m = s.get('M')
    if s.get('status') == 'valid' and m is not None and 0 < m <= n and abs(s.get('score') or 0) < 1e-9:
        # 名单不多于 n 只时榜内就是整张名单，超额只能是 0；这一晚照常计入，只是没得挑（Opal B1）
        notes.append(f'当晚名单只有 {m} 只，全报，超额必为 0')
    return '；'.join(notes)


def _paper_positions(ps: list, cash=None, equity=None, fees=None, last_day=None) -> str:
    from .web import _e

    if not ps:
        return '<p class="empty">现在空仓。</p>'
    rows = ''.join(
        f'<tr><td class="name">{_e(p.get("name") or "")}</td><td class="code">{_e(p.get("code", ""))}</td>'
        f'<td>{_yuan(p.get("shares"))}</td><td>{_px(p.get("buy_price"))}</td><td>{_e(p.get("buy_day") or "—")}</td>'
        f'<td>{_px(p.get("stop"))}</td><td>{_px(p.get("last_close"))}<small>{_e((p.get("last_day") or "")[5:])}</small></td>'
        f'<td>{p.get("held_days", 0)} / {p.get("max_days", "—")}</td>'
        f'<td class="ind">{"待卖（跌停没卖掉）" if p.get("pending_sell") else ""}{_e("；".join(p.get("flags") or []))}</td></tr>'
        for p in ps)
    return ('<div class="tbl"><table><thead><tr><th class="name">名称</th><th class="code">代码</th><th>股数</th><th>买价</th>'
            '<th>买入日</th><th>止损</th><th>最后收盘</th><th>已拿 / 最多</th><th class="ind">备注</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>' + _valuation(ps, cash, equity, fees, last_day))


def _fees_note(t: dict) -> str:
    """一笔买卖闭合后的往返费用和它占买入金额的比例；还拿着就只写已收的买费。"""
    if t.get('buy_fee') is None:
        return ''
    cost = (t.get('buy_price') or 0) * (t.get('shares') or 0)
    fee = t['buy_fee'] + (t.get('sell_fee') or 0)
    if t.get('sell_day') is None:
        return f'买费 {fee:,.2f}'
    return f'费 {fee:,.2f}' + (f'（{fee / cost * 100:.2f}%）' if cost else '')


def _mirror_cell(t: dict, m: dict | None) -> str:
    """同一张买单按机械卖法（只看止损和到期）走的结果：两边同价同量买进、都卖了、都没待核，才写差多少。"""
    from .web import _e, _signed

    if not m:
        return '无对应记录'
    if m.get('buy_price') is None:
        return _e(m.get('status') or '没买到')
    same_entry = (m.get('target_day'), m['buy_price'], m.get('shares')) == (t.get('target_day'), t.get('buy_price'), t.get('shares'))
    if m.get('sell_day') is None:
        return '拿着' if same_entry else '拿着<small>入场不同，不比</small>'
    sell = f'{_e(m["sell_day"][5:])} {_px(m.get("sell_price"))}<small>{_e(m.get("sell_reason") or "")}</small>'
    if not same_entry:
        return sell + '<small>入场不同，不比</small>'
    if t.get('sell_day') is None or t.get('flags') or m.get('flags'):
        return sell
    diff = t['pnl'] - m['pnl']
    return sell + f'<small>agent 多 {_signed(diff, lambda v: f"{v:+,.0f}")} 元</small>'


def _paper_trades(ts: list, mirror: list | None = None) -> str:
    from .web import _e, _signed

    if not ts:
        return '<p class="empty">还没有交易。</p>'
    by_leg = {(m['leg_id'], m.get('code')): m for m in mirror or [] if m.get('leg_id')}
    rows = []
    for t in reversed(ts):
        bought = t.get('buy_price') is not None
        pnl = t.get('pnl')
        sell = (f'{_e((t.get("sell_day") or "")[5:])} {_px(t.get("sell_price"))}<small>{_e(t.get("sell_reason") or "")}</small>'
                if t.get('sell_day') else ('拿着' if bought else '—'))
        fees = _fees_note(t)
        head, _, why = (t.get('status') or '').partition('：')
        rows.append(
            f'<tr><td class="name">{_e(t.get("name") or "")}<small>{_e(t.get("code", ""))}</small></td>'
            f'<td class="code">{_e((t.get("signal_day") or "")[5:])} → {_e((t.get("target_day") or "")[5:])}</td>'
            f'<td class="ind">{_e(head)}{f"<small>{_e(why)}</small>" if why else ""}</td>'
            f'<td>{(_px(t.get("buy_price")) + " × " + _yuan(t.get("shares"))) if bought else "—"}</td>'
            f'<td class="sell">{sell}</td><td>{_signed(pnl, lambda v: f"{v:+,.0f}") if pnl is not None else "—"}'
            + (f'<small class="fee">{_e(fees)}</small>' if fees else '') + '</td>'
            f'<td class="sell">{_mirror_cell(t, by_leg.get((t.get("leg_id"), t.get("code"))))}</td>'
            f'<td>{_yuan(t.get("planned_risk"))}</td>'
            f'<td class="why">{_e(t.get("reason") or "")}'
            + (f'<small>{_e("；".join(t.get("flags") or []))}</small>' if t.get('flags') else '') + '</td></tr>')
    return ('<div class="tbl ptrades"><table><thead><tr><th class="name">票</th><th class="code">下单 → 执行</th>'
            '<th class="ind">结果</th><th>买入</th><th>卖出</th><th>盈亏（扣费）</th><th class="sell">同一笔按机械卖法</th>'
            '<th>计划风险</th><th class="why">理由</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>'
            '<p class="note">计划风险 = (最坏买价 − 止损) × 股数 + 预计双边费用，不能超过下单时总资产的 2%。'
            '跳空低开、跌停卖不掉时，实际亏损会超过计划风险。「费」是这笔买卖两边的手续费、印花税、过户费合计和它占买入金额的比例。'
            '「同一笔按机械卖法」是同一张买单只按止损和到期卖出的结果：两边同价同量买进、都卖了、都没待核时，'
            '才写 agent 比它多赚或少亏多少；只有一边买到，多半是前面的单占了名额或现金，这种不比。'
            '这一列只说明这一笔卖得怎样，不是检验，挑票看「前 5 榜」。</p>')


def _pack(day: str) -> str:
    """当晚封的资料包：只读 data/paper/inputs/<日>/manifest.json 的封存时刻。"""
    path = paths.PAPER / 'inputs' / day / 'manifest.json'
    if not path.is_file():
        return '没封'
    try:
        return datetime.fromisoformat(json.loads(path.read_text(encoding='utf-8-sig'))['generated']).strftime('%H:%M 封')
    except (ValueError, KeyError, TypeError):
        return '封了'


def _rejected(day: str) -> int:
    path = paths.PAPER / 'rejects' / f'{day}.csv'
    if not path.is_file():
        return 0
    with path.open(encoding='utf-8-sig', newline='') as f:
        return sum(1 for _ in csv.DictReader(f))


def _paper_orders(L: dict, now: datetime | None = None) -> str:
    """每个信号日一行：资料包封了没、单子交了没、推没推上私库。从开户那晚起，到最近结算的交易日。"""
    from .web import _e, _md

    now = now or datetime.now(BJ)
    orders = {o.get('signal_day'): o for o in L.get('orders') or []}
    start = (L.get('account') or {}).get('start')
    nights = sorted({*orders, *(L.get('missed') or []), *(L.get('days') or []), start} - {None, ''}, reverse=True)
    rows = []
    for d in nights:
        o, n = orders.get(d), _rejected(d)
        head = f'<tr><td class="name">{_md(d)}</td><td class="code">{_pack(d)}</td>'
        tried = f'被拒 {n} 次。' if n else ''
        if o:
            rows.append(head + f'<td class="c">{"不操作" if o.get("action") == "none" else "下单"}</td>'
                        f'<td>{o.get("n_buys", 0)} / {o.get("n_sells", 0)}</td>'
                        f'<td class="code">{_e((o.get("received_at") or "")[11:16])}</td>'
                        f'<td class="c"><span class="st {"ok" if o.get("pushed") and not o.get("late_local") else "err"}">'
                        f'{("已推送，本机推完晚于 19:00" if o.get("late_local") else "已推送") if o.get("pushed") else "没推上，无凭证"}'
                        f'</span></td><td class="code">{_e((o.get("commit") or "")[:7]) or "—"}</td>'
                        f'<td class="ind msg">{_e(tried + (o.get("note") or ""))}</td></tr>')
        elif now < datetime.fromisoformat(d + 'T19:00:00+08:00'):
            rows.append(head + '<td class="c"><span class="st none">还没交</span></td><td>—</td><td>—</td><td>—</td><td>—</td>'
                        f'<td class="ind msg">{_e(tried)}截至 {now:%H:%M} 还没收到，19:00 截止</td></tr>')
        else:
            rows.append(head + '<td class="c"><span class="st err">没交单</span></td><td>—</td><td>—</td><td>—</td><td>—</td>'
                        f'<td class="ind msg">{_e(tried)}19:00 前没收到单子，这天不操作，已有持仓照规矩走</td></tr>')
    if not rows:
        return '<p class="empty">还没有单子。每个交易日 18:20 叫 agent 下单，19:00 截止。</p>'
    return ('<div class="tbl status-t"><table><thead><tr><th class="name">信号日</th><th class="code">资料包</th>'
            '<th class="c">类型</th><th>买 / 卖</th><th class="code">收单</th><th class="c">私库</th><th class="code">提交</th>'
            f'<th class="ind">说明</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
            '<p class="note">资料包 18:00 到 19:00 之间才封得了，没封就交不了单（电脑那会儿睡着、盘后复盘还没出都会这样）。'
            '收单时间是本机时间。能证明单子在开盘前写好的，是 GitHub 私库 ashare-data 的 Activity 页记下的推送时间，'
            '对着上面的提交号去核对。</p>')


def _paper_rules(acc: dict) -> str:
    from .web import _e

    cap = acc.get('capital', 20000)
    items = (f'本金 {_yuan(cap)} 元，不追加、不取出；只从当晚封存的复盘名单里选；同时最多 2 只；100 股一手，不透支，T+1。',
             '每笔都带止损；按最坏买价到止损的价差加双边费用，不超过下单时总资产的 2%。开盘买必须写最高买价。',
             '每个交易日 18:20 叫 agent 下单，当晚 19:00 截止，交了不能改；第二天早上不能补单。',
             '开盘买只参加集合竞价，开盘涨停就作废。限价买一字涨停不成交；开盘等于或低于挂价按开盘价成交，'
             '否则最低价要比挂价再低 0.3%（穿价）才按挂价成交。规则页的低吸是开盘低于挂价才不用穿价，开盘正好等于挂价时两边算法不同。'
             '一字跌停卖不掉转待卖；盘中跌破止损、收盘封在跌停价的，'
             '也算没卖掉、转待卖（打开过又封回时偏悲观）。限价卖只在第二天有效，价格要高于跌停价。',
             '除权按「持仓上一日收盘 / 当天昨收」折算股数和止损；本地缺日线、对不上时不折算，记待核。',
             '佣金万 2.5、每笔最低 5 元，卖出印花税 0.05%，过户费十万分之一，按分四舍五入。',
             '每晚另报前 5 榜（不占资金）：每只 1 万元、目标日开盘买、跌破买价 7% 止损、最多 3 天，和同晚名单平均比。'
             '这是唯一的检验：第 120 晚时，每晚超额的平均数用 Newey–West（滞后 5 晚）做单边 5% 检验。'
             '缺榜记 0 分、留在分母里；有选择的晚交齐不到 90%、有待核的晚、或从某天起没核清，都不下结论。',
             '随机替身：A1 每条买单（不管成交没有），200 个替身各从同一份名单里自己下得了单的票中随机挑一只，'
             '按同样的价格幅度、止损幅度和资金比例取整一次，再按现金和 2% 风险往下减，只用机械卖法。'
             '「200 个替身里有几个不低于 A1」只作描述，不是检验。',
             '固定在第 120 个交易日收盘算账，不提前、不延长。中途改规矩只能另开新账户，旧账户照样跑完、原样展示。')
    limits = ('已知局限（12-08 首单前发现，按上面的规矩照算，不另做标记）：'
              '一是隔夜买单的目标日正好除权除息时，最高买价、挂价和止损都还是信号日的价格，不折算，'
              '可能按除权后的低开盘价买进、下一个交易日就按旧止损卖出，股价其实没跌；'
              '二是信号日不是 ST、目标日戴帽的票，复盘和竞价按现名剔除，模拟账户和前 5 榜仍按目标日价格算成交。两种都少见。')
    return ('<ul class="prules">' + ''.join(f'<li>{_e(t)}</li>' for t in items) + '</ul>'
            f'<p class="note">{_e(limits)}</p>')


def paper_page(L: dict | None, generated: datetime) -> str:
    """复盘/模拟.html：agent 操盘的模拟账户（data/paper/ledger.json，见 paper.py）。"""
    from .web import _doc, _e, _section, nav

    L = L or {}
    acc = L.get('account') or {}
    warns = []
    if L.get('code_changed'):
        warns.append('第一张单以后结算代码改过，结果按现在的代码重算。')
    if L.get('corrections'):
        warns.append(f'有 {L["corrections"]} 个交易日后来重算的结果和第一次不同（行情修订），原数在 data/paper/corrections.csv。')
    eq = _last((L.get('agent') or {}).get('equity'))
    if eq is not None and eq < acc.get('capital', 20000) * .7:
        warns.append('总资产已经跌到本金的 70% 以下，照规矩继续跑到终点。')
    for f in L.get('flags') or []:
        warns.append(f)
    if L.get('blocked'):
        b = L['blocked']
        warns.insert(0, f'从 {b.get("day")} 起未核（{b.get("reason")}），结算只到 {L.get("last_settled") or "—"}，两项都不下结论。')
    if L.get('pending'):
        warns.append('还没结算的单子：' + '、'.join(
            p if isinstance(p, str) else f'{p.get("signal_day")}（{p.get("reason")}）' for p in L['pending']) + '。')
    if any(o.get('late_local') for o in L.get('orders') or []):
        warns.append('有单子本机推完的时间晚于 19:00，要去私库 Activity 页核对推送时间。')
    last = L.get('last_settled')
    sub = f'账户 {acc.get("id", "A1")}，最后结算到 {last}' if last else '还没开始结算'
    body = [f'<header class="top"><div><h1>模拟账户</h1><p>agent 每晚下单，程序按日线结算，和随机挑的比</p></div>'
            f'<p class="meta">{_e(sub)}<br>生成于 {generated:%m-%d %H:%M}</p></header>',
            f'<p class="warn">{_e(PAPER_NOTE)}</p>',
            ('<ul class="warn plist">' + ''.join(f'<li>{_e(w)}</li>' for w in warns) + '</ul>') if warns else '',
            _section('p-now', '账户', _paper_kpis(L)),
            _section('p-curve', '资金曲线', _paper_curve(L)),
            _section('p-rank', '前 5 榜', _paper_rank(dict((L.get('verdict') or {}).get('ranking') or {}, **(
                L.get('ranking') or {})), acc.get('ranking'))),
            _section('p-pos', '当前持仓', _paper_positions((L.get('agent') or {}).get('positions') or [],
                                                         _last((L.get('agent') or {}).get('cash')), eq, acc.get('fees'), last)),
            _section('p-trades', '每一笔', _paper_trades((L.get('agent') or {}).get('trades') or [],
                                                       (L.get('mirror') or {}).get('trades') or [])),
            _section('p-orders', '下单记录', _paper_orders(L)),
            _section('p-rules', '规矩和判定', _paper_rules(acc), '12-08 登记，之后不改')]
    # 窄屏栏目条横向滚动，「模拟」排在最后会被挤出去，把它滚进来
    script = ("const a=document.querySelector('.views a[aria-current]'),v=a&&a.parentNode;"
              "if(v)v.scrollLeft+=a.getBoundingClientRect().right-v.getBoundingClientRect().right+4;")
    return _doc('模拟账户', nav('模拟', toc=PAPER_TOC) + '<main class="wrap">\n' + '\n'.join(b for b in body if b)
                + '\n</main>\n', script)
