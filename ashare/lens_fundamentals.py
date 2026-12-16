"""企业研究。只使用决策页已经载入的报价、披露和公告。"""
from collections import defaultdict
from datetime import date
from math import isfinite
from statistics import median


UNITS = {'元': 1, '千元': 1_000, '万元': 10_000, '百万元': 1_000_000, '亿元': 100_000_000}
GAP = '未核'


def _fmt(value, unit=''):
    return f'{value:,.2f}{unit}' if value is not None and isfinite(value) else GAP


def _ratio(numerator, denominator):
    if numerator is not None and denominator is not None and denominator > 0:
        return numerator / denominator


def _diff(a, b):
    if a is not None and b is not None:
        return a - b


def _percent(ratio):
    return _fmt(100 * ratio if ratio is not None else None, '%')


def _table(title, columns, rows, note):
    return dict(title=title, columns=columns, rows=rows, note=note)


def _snapshot(history, day, time='23:59'):
    visible = [r for r in history if (r['published'], r.get('time', '23:59')) <= (day, time)]
    current = {(r['type'], r['period'], r.get('title')): r for r in visible}
    reports = {r['period']: r for r in current.values() if r['type'] == '财报' and r['period'] <= day}
    return visible, current.values(), reports


def _denominator(reports, visible, day, firm):
    if not reports:
        return None
    period = max(reports)
    latest = reports[period]
    d = latest['data']
    if firm.get('kind') == '银行':
        return d.get('bvps')
    # 后续版本可能仅更新分红阶段，已生效的股本变更仍按生效日保留。
    capital = [r for r in visible if r.get('shares') and period < r.get('effective', '') <= day]
    shares = max(capital, key=lambda r: (r['effective'], r['published'], r['version']))['shares'] if capital else d.get('shares')
    profit = d.get('profit')
    if not period.endswith('-12-31'):
        annual = reports.get(f'{int(period[:4]) - 1}-12-31', {}).get('data', {}).get('profit')
        increment = _diff(profit, latest.get('prior', {}).get('profit'))
        profit = annual + increment if annual is not None and increment is not None else None
    scale = UNITS.get(firm.get('unit'))
    return _ratio(profit * scale, shares) if profit is not None and scale else None


def _accounts(reports, firm):
    period = max(reports)
    report = reports[period]
    prior = report.get('prior', {})
    d = report['data']
    rows = []
    for key, name in [('revenue', '营业收入同比'), ('profit', '归母净利润同比'), ('core', '扣非归母同比')]:
        growth = _ratio(_diff(d.get(key), prior.get(key)), prior.get(key))
        rows.append([name, _percent(growth)])
    rows += [['扣非归母 / 归母净利润', _percent(_ratio(d.get('core'), d.get('profit')))],
             ['加权净资产收益率', _fmt(d.get('roe'), '%')]]
    if firm['kind'] == '银行':
        for key, name in [('nim', '净利息收益率'), ('npl', '不良贷款率'), ('watch', '关注贷款率'),
                          ('cover', '拨备覆盖率'), ('cet', '核心一级资本充足率')]:
            rows.append([name, _fmt(d.get(key), '%')])
        rows.append(['贷款余额 / 存款余额', _percent(_ratio(d.get('loans'), d.get('deposits')))])
        basis = '银行的经营现金流受存贷款收付影响。息差衡量盈利，关注类贷款与拨备反映信用风险，资本充足率须结合监管要求判断。'
    else:
        previous = reports.get(f'{int(period[:4]) - 1}-12-31', {}).get('data', {})
        end = date.fromisoformat(period)
        days = (end - date(end.year, 1, 1)).days + 1
        rows += [['毛利率', _percent(_ratio(_diff(d.get('revenue'), d.get('cost')), d.get('revenue')))],
                 ['经营净现金 / 合并净利润', _percent(_ratio(d.get('ocf'), d.get('net')))],
                 ['资产负债率', _percent(_ratio(d.get('liabilities'), d.get('assets')))]]
        free = _diff(d.get('ocf'), d.get('capex'))
        scale = UNITS.get(firm.get('unit'))
        rows.append(['经营净现金减购建付现', _fmt(free * scale / 1e8 if free is not None and scale else None, '亿元')])
        debt = d['short'] + d['due'] if d.get('short') is not None and d.get('due') is not None else None
        cash = _diff(d.get('cash'), d.get('restricted'))
        rows.append(['非受限货币资金 / 短借及一年内到期负债', _fmt(_ratio(cash, debt), '倍')])
        for name, balance, flow in [('应收账款周转天数', 'receivable', 'revenue'), ('存货周转天数', 'stock', 'cost')]:
            average = None
            if previous.get(balance) is not None and d.get(balance) is not None:
                average = (previous[balance] + d[balance]) / 2
            rows.append([name, _fmt(_ratio(average * days if average is not None else None, d.get(flow)), '天')])
        basis = '周转天数用年初与期末平均余额 × 本年累计天数 ÷ 同期收入或成本。应收账款不含票据。购建付现包含维持与扩产投入。'
    return _table('三表交叉核对', ['项目', '结果'], rows,
                  f"{period} 累计，{report['published']} 披露。同比用本次披露的可比数，比较基数非正留缺。{basis}")


def _operating_risk(reports, firm):
    period = max(reports)
    latest = reports[period]
    current, prior = latest['data'], latest.get('prior', {})
    opening = reports.get(f'{int(period[:4]) - 1}-12-31', {}).get('data', {})
    nonrecurring = _diff(current.get('profit'), current.get('core'))
    scale = UNITS.get(firm.get('unit'))
    rows = [['归母与扣非利润差额', _fmt(nonrecurring * scale / 1e8 if nonrecurring is not None and scale else None, '亿元'),
             '同一报告期归母净利润减扣非归母净利润']]
    if firm['kind'] == '银行':
        for key, name in [('bad', '不良贷款余额'), ('loans', '贷款余额')]:
            rows.append([name + '较年初', _percent(_ratio(_diff(current.get(key), opening.get(key)), opening.get(key))),
                         '对照余额与不良率，核对贷款规模变化'])
        for key, name in [('watch', '关注贷款率'), ('late', '逾期贷款率'), ('cover', '拨备覆盖率'), ('cet', '核心一级资本充足率')]:
            rows.append([name + '较年初', _fmt(_diff(current.get(key), opening.get(key)), '个百分点'),
                         '期末与上年末之差，关注与逾期贷款分类有重叠'])
        rows += [['信用成本', _fmt(current.get('credit'), '%'), '当期披露的年化信用成本'],
                 ['净利息收入占营业收入', _percent(_ratio(current.get('interest'), current.get('revenue'))), '衡量收入对利差业务的依赖'],
                 ['信用减值损失占营业收入', _percent(_ratio(_diff(0, current.get('impairment')), current.get('revenue'))),
                  '按费用方向列示，净转回可为负']]
    else:
        for key, name, denominator in [('ocf', '经营净现金 / 合并净利', 'net'), ('received', '销售收现 / 营收', 'revenue'),
                                       ('cost', '营业成本 / 营收', 'revenue')]:
            now = _ratio(current.get(key), current.get(denominator))
            then = _ratio(prior.get(key), prior.get(denominator))
            delta = _diff(now, then)
            rows.append([name + '同比变动', _fmt(delta * 100 if delta is not None else None, '个百分点'),
                         '本年累计与上年同期比较，销售收现可能含税'])
        for key, name in [('receivable', '应收账款'), ('stock', '存货'), ('advance', '合同负债'), ('payable', '应付账款')]:
            rows.append([name + '较年初', _percent(_ratio(_diff(current.get(key), opening.get(key)), opening.get(key))),
                         '期末与上年末余额比较'])
        inflows = _diff(current.get('depositIn'), prior.get('depositIn'))
        outflows = _diff(current.get('depositOut'), prior.get('depositOut'))
        if 'depositIn' in current or 'depositOut' in current:
            impact = _diff(inflows, outflows)
            rows.append(['存款及同业款项对经营净现金同比变动的贡献',
                         _fmt(impact * scale / 1e8 if impact is not None and scale else None, '亿元'),
                         '两项存款净流入增量减存放央行与同业净支出增量，余项仍需核对'])
    return _table('盈利质量与经营风险', ['核对项', '结果', '解读口径'], rows,
                  f"取 {period} 财报（{latest['published']} 披露）。同比缺本期或同期字段、期初比较缺上年末余额或比例时留缺。")


def _dividend_model(current, day):
    dividends = [r for r in current if r['type'] == '分红' and r['period'].endswith('-12-31')
                 and r['period'] <= day and r.get('stage') == '实施公告' and r.get('pay') and r['pay'] <= day]
    if not dividends:
        return None, None, '股息折现缺已到派息安排日的年度分红实施公告。'
    div = max(dividends, key=lambda r: r['period'])
    missing = [name for key, name in [('interim', '中期'), ('final', '末期')] if div.get(key) is None]
    if missing:
        return div, None, '股息折现缺' + '、'.join(missing) + '每股含税股息，未披露金额不能当零。'
    annual = div['interim'] + div['final']
    if annual <= 0:
        return div, None, '全年每股股息非正，缺持续正分派的模型基数。'
    rows = []
    for rate in (0.08, 0.10, 0.12):
        rows.append([f'{rate:.0%}', *[_fmt(annual * (1 + growth) / (rate - growth), '元')
                                     for growth in (-0.02, 0, 0.02)]])
    basis = (f"{div['period'][:4]} 年每股含税股息 {div['interim']} ＋ {div['final']} 元，"
             f"取 {div['published']} 实施公告（{div.get('ref') or '年度分红'}），派息安排日 {div['pay']}。"
             '假设今后每年年末分派一次，首年股息为基数乘以（1＋永续增速）。每股折现值＝首年股息 ÷（权益折现率－永续增速）。'
             '两组参数均为假设，历史分派能否持续待核，未扣个人税费。')
    return div, _table('股息折现敏感情景', ['权益折现率', '每年减息 2%', '股息持平', '每年增息 2%'], rows, basis), ''


def _history(firm, history, prices, day, close):
    years = defaultdict(list)
    for when, price in sorted(prices.items()):
        if when >= day or price <= 0:
            continue
        visible, _, reports = _snapshot(history, when, '15:00')
        value = _ratio(price, _denominator(reports, visible, when, firm))
        if value is not None:
            years[when[:4]].append((when, value))
    visible, _, reports = _snapshot(history, day, '15:00')
    current = _ratio(close, _denominator(reports, visible, day, firm)) if close and close > 0 else None
    rows = []
    for year, samples in sorted(years.items()):
        values = sorted(v for _, v in samples)
        quartiles = []
        for q in (0.25, 0.50, 0.75):
            index = (len(values) - 1) * q
            lo = int(index)
            hi = min(lo + 1, len(values) - 1)
            quartiles.append(_fmt(values[lo] + (index - lo) * (values[hi] - values[lo]), '倍'))
        rank = sum(v <= current for v in values) / len(values) if current is not None else None
        rows.append([year, samples[0][0], samples[-1][0], len(values), *quartiles, _percent(rank)])
    note = ('银行用普通股每股净资产算市净率，其他企业用近四季归母和可见股本算市盈率。'
            '逐日用未复权收盘和当日 15:00 可见披露，无时刻按日终。历史样本排除研究当日，四分位数在线性插值后显示。'
            '当前分位为各年有效样本中倍数小于或等于研究日倍数的比例。')
    if current is None:
        note += '研究日缺有效收盘或收盘时可核的正分母。'
    else:
        note += f'研究日倍数 {_fmt(current, "倍")}。'
    if not rows:
        note += '历史可配对样本为零，需同日未复权收盘和当时已披露的正分母。'
    return _table('历年可见估值', ['年份', '首个样本', '末个样本', '有效日数', '25%分位', '中位数', '75%分位', '当前分位'], rows, note)


def _event_table(visible, news, start, day):
    rows = []
    for r in visible:
        if r['type'] not in ('分红', '公告'):
            continue
        detail = r.get('note', '')
        if r['type'] == '分红':
            name = r['period'][:4] + ' 年末期分红'
            if r.get('final') is not None and r['stage'] != '终止':
                detail = f"末期每股含税 {r['final']} 元。" + detail
            if r.get('pay'):
                detail += f" 派息安排 {r['pay']}，" + ('尚未到期。' if day < r['pay'] else '已到计划日，实际到账未核。')
        else:
            name = r['title']
        rows.append([r['published'], name, r['stage'], detail])
    for n in (news or {}).get('rows', []):
        if n.get('day') and start <= n['day'] <= day:
            title = n['title']
            stage = '已见标题'
            if any(word in title for word in ('终止', '取消', '未通过')):
                stage = '标题涉及终止或未通过'
            elif any(word in title for word in ('预案', '提议', '拟', '草案')):
                stage = '标题涉及提议'
            elif '实施公告' in title:
                stage = '标题涉及实施安排'
            rows.append([n['day'], title, stage, '具体金额、条件和执行进度待原文核对。'])
    rows.sort(key=lambda row: row[0], reverse=True)
    coverage = '近期开列范围内已查公告。' if news is not None else '近期公告清单未核。'
    return _table('事件进度与股东回报', ['披露日', '事项', '当时阶段', '执行情况与待核项'], rows,
                  coverage + '同一事项按披露日列出各阶段，分红预案、批准与实施安排分别显示，各版金额不能累加。')


def build(data, desk) -> dict:
    """生成日终研究截面。data 与 desk 分别为决策页输入与构建结果。"""
    day = desk['day']
    stocks = desk.get('stocks', {})
    feed = desk.get('feed', {})
    if feed.get('day') != day:
        feed = {}
    company = desk.get('company', {})
    firms = company.get('companies', {})
    summaries = {c: r for c, r in feed.get('reports', {}).items()
                 if r.get('period') and r['period'] <= r.get('published', '') <= day}
    values = {}
    peers = defaultdict(dict)
    for code, record in feed.get('values', {}).items():
        industry = stocks.get(code, {}).get('industry')
        values[code] = {}
        for key in ('pe', 'pb'):
            source = record.get(key + 'Source', '')
            value = record.get(key)
            if value is None or not isfinite(value) or value <= 0:
                continue
            if source != '腾讯' and not (source.endswith('财报估算') and code in summaries):
                continue
            values[code][key] = (value, source)
            if industry and industry not in ('未知', '未分类', '—'):
                peers[industry, key, source][code] = value

    codes = (set(firms) | summaries.keys() | values.keys() | feed.get('news', {}).keys()
             | set(desk.get('candidates', [])) | set(desk.get('extra', [])))
    details, overview = {}, []
    deep_count = 0
    for code in sorted(codes & stocks.keys()):
        quote = stocks[code]
        name = quote.get('name') or code
        industry = quote.get('industry') or GAP
        firm = firms.get(code, {})
        bank = firm.get('kind') == '银行' or '银行' in industry
        history = sorted(firm.get('records', []), key=lambda r: (r['published'], r.get('time', '23:59'), r['version']))
        visible, current, reports = _snapshot(history, day)
        tables, notes = [], []
        latest = reports[max(reports)] if reports else {}
        summary = summaries.get(code, {})
        metrics = [['行业', industry]]
        title = '财报资料未核'
        explanation = '三表与同期可比数据不足。'
        if latest:
            deep_count += 1
            tables.append(_accounts(reports, firm))
            tables.append(_operating_risk(reports, firm))
            metrics += [['三表报告期', latest['period']], ['三表披露日', latest['published']]]
            title = '银行息差、资产质量与资本' if bank else '盈利、回款与周转'
            explanation = latest.get('note') or '已核对最近一期可见财报。'
            if latest.get('operation'):
                notes.append(latest['operation'])
            if latest.get('ref'):
                notes.append('三表出处：' + latest['ref'])
            industry_rows = []
            latest_industry = {}
            for r in sorted(current, key=lambda item: item['period']):
                if r['type'] == '行业' and r['period'] <= day:
                    latest_industry[r['title']] = r
            for label, r in latest_industry.items():
                for k, v in r.get('metrics', {}).items():
                    industry_rows.append([label, r['period'], r['published'], k, _fmt(v)])
            if industry_rows:
                tables.append(_table('行业披露', ['参照对象', '统计期', '披露日', '指标', '数值'], industry_rows,
                                     '取各参照对象的最近披露，行业统计与公司销售、利润的传导时差待核。'))
        if summary:
            if not latest:
                title = '可核财报摘要'
                explanation = f"归母净利润同比 {_fmt(summary.get('yoy'), '%')}，周转与偿债明细待三表。"
            rows = []
            for key, label in [('revenue', '营业收入'), ('profit', '归母净利润'), ('core', '扣非归母'), ('ocf', '经营净现金')]:
                amount = summary.get(key)
                rows.append([label, _fmt(amount / 1e8 if amount is not None else None, '亿元')])
            rows += [['归母同比', _fmt(summary.get('yoy'), '%')], ['加权净资产收益率', _fmt(summary.get('roe'), '%')],
                     ['资产负债率', _fmt(summary.get('debt'), '%')]]
            rows.append(['扣非归母 / 归母净利润', _percent(_ratio(summary.get('core'), summary.get('profit')))])
            tables.append(_table('决策财报摘要', ['项目', '结果'], rows,
                                 f"{summary['period']} 累计，{summary['published']} 披露，来源{summary.get('source', GAP)}。"))

        key, label = ('pb', '市净率') if bank else ('pe', '市盈率')
        close = quote.get('close')
        multiple, source = values.get(code, {}).get(key, (None, ''))
        # 详表公司未必进入当日补数范围。仍展示单一来源的同行截面及其来源。
        peer_source = source or max((s for ind, k, s in peers if ind == industry and k == key),
                                    key=lambda s: (len(peers[industry, key, s]), s), default='')
        comparable = peers.get((industry, key, peer_source), {})
        others = [v for c, v in comparable.items() if c != code]
        metrics.extend([[label + '（同日决策估值）', _fmt(multiple, '倍')], ['同口径同行数', str(len(others))],
                        ['同行' + label + '中位数', _fmt(median(others), '倍') if others else GAP]])
        notes.append(f'同行限同日、同业、同估值来源的正倍数样本，剔除自身。公司估值取自{source or GAP}，同行样本取自{peer_source or GAP}。')
        base = _denominator(reports, visible, day, firm) if reports else None
        scenario_source = '日终可见三表'
        if base is None and summary:
            base = summary.get('bv' if bank else 'ttm')
            scenario_source = '决策财报摘要'
        if reports:
            tables.append(_history(firm, history, company.get('prices', {}).get(code, {}), day, close))
        else:
            notes.append('逐年估值缺当时可见的三表和未复权价格。')
        div, model, gap = _dividend_model(current, day)
        if div:
            annual = div['final'] + div['interim'] if None not in (div.get('interim'), div.get('final')) else None
            metrics.append([div['period'][:4] + ' 年度含税股息 / 现价', _percent(_ratio(annual, close))])
        if model:
            tables.append(model)
        else:
            notes.append(gap)
        if close and close > 0 and base is not None and base > 0:
            rows = []
            for shock in (-0.1, 0, 0.1):
                changed = base * (1 + shock)
                rows.append([f'{shock:+.0%}', _fmt(changed, '元'), _fmt(close / changed, '倍')])
            basis = '普通股每股净资产' if bank else ('滚动基本每股收益' if scenario_source == '决策财报摘要' else '近四季归母净利 / 可见股本')
            tables.append(_table('固定收盘价的敏感情景', ['分母变动', '每股基数', label], rows,
                                 f'{scenario_source}，{basis}。固定收盘 {_fmt(close, "元")}，只改变分母。'))
        else:
            notes.append('缺正数每股基数或当日有效收盘，敏感情景未核。')

        news = feed.get('news', {}).get(code)
        events = _event_table(visible, news, feed.get('start') or day, day)
        tables.append(events)
        details[code] = dict(title=title, summary=explanation, metrics=metrics, tables=tables, notes=notes)
        overview.append([code, name, industry, latest.get('period', GAP), summary.get('period', GAP),
                         _fmt(multiple, '倍'), len(others)])
    return dict(title=f'{deep_count} 家可逐项核对三表',
                summary=f'截至 {day} 日终，{len(details)} 家进入核对范围。财报摘要、三表和公告各自标明披露进度。',
                metrics=[['三表覆盖', str(deep_count)], ['决策财报摘要', str(len(summaries.keys() & details.keys()))]],
                tables=[_table('公司资料覆盖', ['代码', '公司', '行业', '三表报告期', '摘要报告期', '同日估值', '可比同行数'],
                               overview, '银行列市净率，其他企业列市盈率。同行仅含当日决策资料已覆盖的其他公司。')],
                notes=[company['error']] if company.get('error') else [], byCode=details)
