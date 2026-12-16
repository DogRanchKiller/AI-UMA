"""将同日离线研究摘要排进决策页，不把原始答卷和逐日样本嵌入网页。"""
import json
from html import escape

from . import paths, web
from .lab import stage_text


def _pct(x):
    return web._signed(x, '{:+.2f}%'.format)


def _points(x):
    return web._signed(x, ('{:+.3f}' if x and abs(x) < .005 else '{:+.2f}').format)


def _table(headers, rows):
    head = ''.join(f'<th scope="col">{h}</th>' for h in headers)
    body = ''.join(f'<tr><th scope="row">{name}</th>' + ''.join(f'<td>{v}</td>' for v in values) + '</tr>'
                   for name, *values in rows)
    return f'<div class="tbl lab-brief"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _models(stage):
    rows = [r for r in stage.get('comparison', []) if r['days']]
    if not rows:
        return f'<p>{escape(stage["summary"])}</p>'
    ref = rows[0]
    table = _table(['模型', '五日净均', '较全样本（点）'], [
        (escape(r['name']), _pct(r['model_pct']), _points(r['vs_universe_pp'])) for r in rows])
    return (f'<p>{ref["days"]:,} 个共同样本外交易日，按日等权。全样本 {_pct(ref["universe_pct"])}，'
            f'五日涨幅榜 {_pct(ref["base_pct"])}。</p>{table}'
            '<p class="note">差值单位为百分点。持有期有重叠，不能把均值当作账户累计收益。</p>')


def _strategies(stage):
    groups = {}
    for name, rule in stage['metrics'].items():
        for period, m in rule['periods'].items():
            if m['days']:
                groups.setdefault(period, []).append((name, m))
    if not groups:
        return '<p>尚无可配对的期限。</p>'
    default = '3' if '3' in groups else min(groups, key=int)
    options, tables = [], []
    for period in sorted(groups, key=int):
        n = int(period)
        options.append(f'<option value="{n}"{" selected" if period == default else ""}>{n} 日</option>')
        rows = sorted(groups[period], key=lambda pair: -pair[1]['spread_pp'])
        table = _table(['策略', '配对日', '净均', '差（点）'], [
            (escape(name), v['days'], _pct(v['net_pct']), _points(v['spread_pp'])) for name, v in rows])
        tables.append(f'<div data-period="{n}"{"" if period == default else " hidden"}>{table}</div>')
    return (f'<div class="lab-period"><h3>策略表现</h3><label>持有期<select id="lab-period">{"".join(options)}</select>'
            f'</label></div>{"".join(tables)}<p class="note">按触发组减同日未触发组的收益差排序。'
            '不同策略的对照组和配对日可能不同。</p>')


def _losses(stage):
    losses = stage.get('losses')
    if not losses:
        return ''
    rows = []
    for key, name in [('fixed', '固定仓'), ('drawdown', '回撤降仓'), ('combined', '三项合用')]:
        if key not in losses:
            continue
        m, trades = stage['metrics'][key], losses[key]
        rows.append((name, f"{trades['losses']}/{trades['closed']}", _pct(m['net_pct']),
                     f"{m['max_drawdown_pct']:.2f}%"))
    fixed, combined = stage['metrics']['fixed'], stage['metrics']['combined']
    comparison = ''
    if reduced := stage['metrics'].get('drawdown'):
        comparison = ('<p>回撤降仓仅作历史对照。收盘净值较峰值回撤达到 5%，次日首仓预算从 25% 减至 12.5%，低于 5% 恢复。'
                      f"有新标的时调低预算 {reduced['reduced_days']} 日，累计费用 {reduced['fees']:,.2f} 元。"
                      f"收盘空仓 {reduced['cash_days']} 日，固定仓 {fixed['cash_days']} 日。全程空仓按无息计，收益和回撤均为零。</p>")
        if stage.get('attribution'):
            comparison += (f"<p>回撤降仓较固定仓，成交笔数变化 {reduced['fills']-fixed['fills']:+,} 笔，"
                           f"费用变化 {reduced['fees']-fixed['fees']:+,.2f} 元。各组每日盈亏与权益变化均已对平。</p>")
    return ('<p>每天取放量突破中量比最高的一只。三项指动态首仓、加减仓和退出。</p>'
            + _table(['方案', '亏损/已平', '累计净收益', '最大回撤'], rows)
            + comparison
            + f'<p>固定仓累计费用 {fixed["fees"]:,.2f} 元，三项合用 {combined["fees"]:,.2f} 元，均已扣除。</p>'
            '<p class="note">资金不足一手会跳过交易。明细中已平仓亏损的各项对照有重叠，不能相加。</p>')


def _short_term(stage):
    if not stage:
        return ''
    m, gate = stage['metrics'], stage['gate']
    if not m['base']['days']:
        return f'<div class="panel pad"><h3>三日选股对照</h3><p>{escape(stage["summary"])}</p></div>'
    table = _table(['方法', '空仓日', '三日净均', '仅成交'], [
        (label, m[key]['cash'], _pct(m[key]['mean_pct']), _pct(m[key]['trade_pct']))
        for key, label in [('base', '原四项'), ('rich', '扩充特征'), ('filter', '失败过滤'), ('adaptive', '环境选择')]])
    progress = gate['forward']['batches'] if 'forward' in gate else None
    status = f'前向验证 {progress} 批不重叠。' if progress is not None else ''
    details = ''
    for title, lines in [('逐年表现、失败事件与市场环境', stage['lines'][:stage['lines'].index('### 入场和退出')]),
                         ('入场与退出时点对照', stage['timing']['lines']),
                         ('逐项去除特征、分买点训练与两万元组合', stage.get('split',{}).get('lines')),
                         ('三日模型晋级条件', gate['lines'])]:
        if not lines:
            continue
        details += f'<details><summary>{title}</summary>{web.md_html(stage_text({"lines": lines}))[1]}</details>'
    return (f'<div class="panel pad"><h3>三日选股对照</h3><p>{m["base"]["days"]:,} 个共同信号日，'
            f'同日全样本 {_pct(m["market"]["mean_pct"])}。环境方案{escape(gate["verdict"])}{status}</p>'
            f'<details><summary>三日净收益与过滤结果</summary>{table}<p class="note">三日净均计入主动空仓，空仓收益为零。未成交或缺结果的日期已排除。</p>'
            f'<p>{escape(stage["audit"])}</p></details>{details}</div>')


def _render(report):
    stages = report['stages']
    version = stages['8']['metrics']
    gate = version['gate']
    paired = version['comparison']
    change = (f"{paired['days']} 个同口径交易日，岭回归五日均值较前版 {_points(paired['excess_pp'])} 个百分点。"
              if paired['days'] else '暂无可比的前版结果。')
    verified = sum(d >= report['start'] for d in report['verified'])
    notes = ''.join(f'<p>{escape(line)}</p>' for line in report.get('coverage', {}).get('lines', []))

    def detail(i, label):
        stage = stages[i]
        body = web.md_html(stage_text(stage))[1]
        return f'<details><summary>{label}</summary>{body}</details>'

    return f'''<h2>模型研究 <small>{escape(report['start'])} 至 {escape(report['day'])}</small></h2>
    <div class="panel pad lab-lead"><h3>前向验证 <small>不改变 D1 预案</small></h3>
    {('<p>三日环境选择：'+escape(stages['9']['gate']['verdict'].rstrip('。'))+'。</p>') if '9' in stages else ''}
    <p>五日岭回归：{gate['days']} 批不重叠，{escape(gate['verdict'])}。</p>
    <p>{escape(stages['7']['summary'])}</p>{detail('7', '盲评与反方核对')}
    <details><summary>样本覆盖 · {report['days']:,} 个信号日</summary>
    <p>共 {report['rows']:,} 个股票日，{verified} 日可核当日名称。早期可能混入 ST，退市股覆盖不完整。</p>
    {notes}</details></div>
    {_short_term(stages.get('9'))}
    <div class="panel pad"><h3>五日选股对照</h3><details><summary>模型表现与同日基准</summary>{_models(stages['6'])}</details>
    {detail('6', '逐年表现与训练方法')}
    <details><summary>版本对照 · {escape(report['version'][:12])}</summary>
    <p>{change}</p>{web.md_html(stage_text(stages['8']))[1]}</details></div>
    <div class="panel pad"><h3>亏损复盘 <small>独立两万元历史组合</small></h3>
    <details><summary>亏损笔数、费用与回撤</summary>{_losses(stages['5']) or '<p>' + escape(stages['5']['summary']) + '</p>'}</details>
    {detail('5', '查看选股、入场、仓位与退出明细')}
    <p>{escape(stages['1']['summary'])}</p></div>
    <div class="panel pad">{_strategies(stages['3'])}{detail('3', '触发条件与全部期限')}
    <p>{escape(stages['2']['summary'])}</p>{detail('2', '按市场环境看五日表现')}
    <p>{escape(stages['4']['summary'])}</p>{detail('4', '资金、行业与公告覆盖')}</div>'''


def panel(day):
    file = paths.DATA / 'research' / 'model-lab' / 'latest.json'
    try:
        report = json.loads(file.read_text(encoding='utf-8'))
        if report['day'] == day:
            return _render(report)
        reason = f"研究日期 {escape(report['day'])} 与本页不同。"
    except FileNotFoundError:
        reason = '尚未生成研究报告。'
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        reason = '研究报告读取失败或内容不完整。'
    return f'<h2>模型研究</h2><p>{reason}请等待本机补数完成后重新打开。</p>'
