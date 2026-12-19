"""主板行业收盘回看。逐日核对成分和资金，价格广度独立于资金金额。"""
from datetime import date
from itertools import islice

import pandas as pd

from . import brief_changes, exchange_calendar, flow_audit, paths, report, scout, sources


def _concentration(group, net):
    if not net or len(group) < 2:
        return None
    # 分母只取同向个股，避免正负抵消后把头部占比放大到 100% 以上。
    direction = group.net_main if net > 0 else -group.net_main
    code = direction.idxmax()
    value = float(group.at[code, 'net_main'])
    rest = round(net - value, 2)
    others = group.drop(code)
    return dict(code=code, name=str(group.at[code, 'name']), net_yuan=value,
                share=round(float(direction[code] / direction[direction > 0].sum()), 6),
                rest_yuan=rest, flipped=rest * net < 0,
                rest_inflow=int(others.net_main.gt(0).sum()), rest_up=int(others.pct.gt(0).sum()),
                rest_priced=int(others.pct.count()))


def _afternoon(audit, gaps, evidence):
    end, noon = audit.close.rows, audit.noon.rows
    if audit.noon.issue or not audit.noon.count:
        gaps.append(f'午后不拆分，{audit.split_detail}。')
        return None
    if 'trade_date' not in noon and not (paths.day_dir(audit.day) / 'midday.sha256').is_file():
        gaps.append('午间档无日期凭据，午后不拆分。')
        return None
    evidence.append(f'data/daily/{audit.day}/midday.csv · {audit.noon.detail}')
    am = noon.reindex(end.index)
    if not audit.split:
        gaps.append(f'午后不拆分，{audit.split_detail}。')
        return am[['net_main']].rename(columns={'net_main': 'am'})
    invalid = sources.invalid_splits(end, noon)
    valid = end.amount.gt(am.amount) & ~end.index.isin(invalid)
    pm = (end.net_main - am.net_main).round(2).where(valid)
    if pm.isna().any():
        gaps.append(f'午后只比较同源且成交额有效的 {pm.count()}/{len(end)} 只，缺值和异常不补零。')
    return pd.DataFrame(dict(am=am.net_main, pm=pm))


def _segments(group, periods, audit, net):
    info = dict(pm_count=0, pm_inflow=None, in_to_out=None, out_to_in=None, split_text='')
    if periods is None:
        return info
    sample = periods.loc[group.index]
    if 'pm' not in sample:
        am = sample.am.dropna()
        if len(am):
            info['split_text'] = f'午间{audit.noon.source}净入 {int(am.gt(0).sum())}/{len(am)} 家，仅列分布'
        return info
    paired = sample.dropna()
    if paired.empty:
        return info
    am, pm = paired.am, paired.pm
    into = int((am.lt(0) & pm.gt(0)).sum())
    out = int((am.gt(0) & pm.lt(0)).sum())
    text = (f'{audit.close.source}同源可拆 {len(pm)}/{len(group)} 家，上午净入 {int(am.gt(0).sum())} 家，'
            f'午后净入 {int(pm.gt(0).sum())} 家，入转出 {out} 家，出转入 {into} 家')
    if net is not None and audit.split_ok and len(pm) == len(group):
        morning, afternoon = round(float(am.sum()), 2), round(float(pm.sum()), 2)
        info.update(am_yuan=morning, pm_yuan=afternoon)
        text += f'，行业上午 {report._yi(morning)}、午后 {report._yi(afternoon)}'
        if morning * afternoon < 0:
            text += '，午后由入转出' if morning > 0 else '，午后由出转入'
    info.update(pm_count=len(pm), pm_inflow=int(pm.gt(0).sum()), in_to_out=out, out_to_in=into, split_text=text)
    return info


def _ranks(days):
    if len(days) < 2:
        return {}
    _, groups, today = days[0]
    _, old_groups, prior = days[1]
    matched = [k for k, v in today.items() if v['n'] > 1 and groups[k] == old_groups.get(k)
               and v['priced'] == v['n'] == prior[k]['priced']]
    if not matched:
        return {}
    ranks = [pd.Series({k: frame[k]['median'] for k in matched}).rank(ascending=False, method='min')
             for frame in (prior, today)]
    return {k: (int(ranks[0][k]), int(ranks[1][k])) for k in matched}


def _leaders(old, group, field, label):
    first, last = old[field], group[field]
    if first.max() <= 0 and last.max() <= 0:
        return ''
    if any(v.max() > 0 and v.eq(v.max()).sum() > 1 for v in (first, last)):
        return f'{label}并列，无法确认单一领先股变化'
    fmt = report._yi if field == 'net_main' else lambda x: f'{x:+.2f}%'
    a, b = first.idxmax(), last.idxmax()
    if first.max() <= 0:
        return f'上日无正值，当日{label}为{group.at[b, "name"]} {fmt(last[b])}'
    before = f'{old.at[a, "name"]} {fmt(first[a])}'
    if last.max() <= 0:
        return f'上日{label}为{before}，该股当日 {fmt(last[a])}，行业内无正值'
    if a == b:
        return f'{label}仍为{before} → {fmt(last[a])}'
    return f'{label}从{before}换为{group.at[b, "name"]} {fmt(last[b])}，前一日领先股当日 {fmt(last[a])}'


def _rotation(name, group, days, ranks, previous, tags):
    if name not in ranks:
        return '上日成分或价格不可比，轮动待核' if len(group) > 1 else '单股行业，轮动待核'
    date_before, _, prior = days[1]
    prev, now = prior[name], days[0][2][name]
    before, after = ranks[name]
    parts = [f'较 {date_before[5:]}，上涨 {prev["up"]} → {now["up"]} 家，中位数 {prev["median"]:+.2f}% → {now["median"]:+.2f}%']
    if len(ranks) > 1:
        parts.append(f'在 {len(ranks)} 个可比行业中排名 {before} → {after}')
        if after > before and now['median'] > prev['median']:
            parts.append('中位数提高，但相对排名下降')
        elif after < before and now['median'] < prev['median']:
            parts.append('中位数降低，但相对排名上升')
    if now['up'] != prev['up']:
        tags.append('上涨面扩大' if now['up'] > prev['up'] else '上涨面收窄')
    if prev['median'] > 0 > now['median'] and now['up'] < prev['up']:
        tags.append('价格退潮风险')
    elif prev['median'] < 0 < now['median'] and now['up'] > prev['up']:
        tags.append('价格回暖')
    old = previous.loc[group.index]
    parts.append(_leaders(old, group, 'pct', '涨幅第一'))
    return '，'.join(filter(None, parts))


def _history(name, members, days):
    values = []
    for _, groups, sectors in days:
        item = sectors.get(name)
        if not item or groups[name] != members or item['net_yuan'] is None:
            break
        values.append(item['net_yuan'])
    if len(values) < 2:
        reason = f'（{days[1][0][5:]} 资金或成分不可比）' if values and len(days) > 1 else ''
        return None, '连续性待核' + reason
    streak = 0
    for amount in values:
        if amount * values[0] <= 0:
            break
        streak += 1
    text = f'最近可比 {len(values)} 日，净入 {sum(v > 0 for v in values)} 日'
    if streak:
        text += f'，窗口内连续净{"入" if values[0] > 0 else "出"} {streak} 日'
    if len(values) < len(days):
        text += f'（{days[len(values)][0][5:]} 资金或成分不可比）'
    return streak, text


def _describe(item):
    n, median, net = item['n'], item['median'], item['net_yuan']
    parts = []
    if median is not None:
        parts.append(f'涨跌中位数 {median:+.2f}%，上涨 {item["up"]}/{item["priced"]} 家')
    else:
        parts.append('涨跌待核')
    parts.append(item['rotation'])
    if item['covered']:
        parts.append(f'收盘{item["source"]}净入 {item["inflow"]}/{item["covered"]} 家')
    if item['split_text']:
        parts.append(item['split_text'])
    parts.append('行业净额 ' + (report._yi(net) if net is not None else '待核'))
    top = item['leader']
    if top:
        side = '净入' if net > 0 else '净出'
        parts.append(f'{side}第一 {top["name"]} {report._yi(top["net_yuan"])}，占同向金额 {top["share"]:.1%}')
        parts.append(f'剔除后 {report._yi(top["rest_yuan"])}，其余 {top["rest_inflow"]}/{n-1} 家净入'
                     + (f'、{top["rest_up"]}/{top["rest_priced"]} 家上涨' if top['rest_priced'] else ''))
    if item['flow_change']:
        parts.append(item['flow_change'])
    parts.append(item['continuity'])
    return '。'.join(parts) + '。'


def _snapshots(audits, gaps, evidence):
    days = []
    for audit in audits:
        batch = audit.close
        if not batch.quotes_ok:
            gaps.append(f'{audit.day} {batch.issue}，连续性在此中断。')
            days.append((audit.day, {}, {}))
            continue
        evidence.append(f'data/daily/{audit.day}/market.csv · {batch.detail}')
        frame = batch.rows
        notes = []
        names = scout._industries(frame, islice(brief_changes._prior_days(audit.day), 60), notes)
        gaps.extend(f'{audit.day} {text}' for text in notes)
        snapshot = flow_audit.industry_day(audit, names.replace('', pd.NA))
        groups = {key: frozenset(index) for key, index in frame.groupby(names).groups.items() if key}
        days.append((audit.day, groups, snapshot['sectors']))
        if not batch.ok or batch.source != '东财':
            reason = batch.issue or ('新浪仅核同日个股分布' if batch.source == '新浪' else '收盘资金覆盖不足')
            gaps.append(f'{audit.day} {reason}，行业净额和连续性待核。')
        elif snapshot['fallback'] or snapshot['unmapped']:
            # 缺分类时不能保证行业完整，仍保留当日分布。
            for item in snapshot['sectors'].values():
                item['net_yuan'] = None
            gaps.append(f'{audit.day} 行业分类不齐，未合计净额。')

    if len(days) < 5:
        gaps.append(f'交易日历只覆盖 {len(days)} 日。')
    return days


def build(day: str) -> dict:
    gaps, rows, sectors = [], [], {}
    result = dict(day=day, summary='行业资金与价格待核', rows=rows, gaps=gaps, sources=[], sectors=sectors)
    try:
        when = date.fromisoformat(day)
    except (ValueError, TypeError):
        gaps.append('研究日格式应为 YYYY-MM-DD。')
        return result
    if str(when) != day or not exchange_calendar.is_session(when):
        gaps.append('非交易日或交易日历待核。')
        return result
    audits = flow_audit.history(day, 0, limit=5)
    current = audits[0]
    close = current.close
    if not close.quotes_ok:
        gaps.append(f'{day} {close.issue}，无法判断行业扩散与资金连续性。')
        if current.noon.quotes_ok:
            gaps.append('只有午间行情，不能代替收盘。')
        return result

    days = _snapshots(audits, gaps, result['sources'])
    _, groups, today = days[0]
    if not today:
        gaps.append('当日无可核行业。')
        return result
    periods = _afternoon(current, gaps, result['sources'])
    ranks = _ranks(days)
    previous = audits[1].close.rows.copy() if len(audits) > 1 else None
    if ranks:
        previous['pct'] = pd.to_numeric(previous.pct, errors='coerce')
    frame = close.rows.copy()
    frame['pct'] = pd.to_numeric(frame.pct, errors='coerce').replace([float('inf'), -float('inf')], float('nan'))
    for name, item in today.items():
        members = groups[name]
        group = frame.loc[sorted(members)]
        net, median = item['net_yuan'], item['median']
        split = _segments(group, periods, current, net)
        top = _concentration(group, net)
        streak, continuity = _history(name, members, days)
        tags = []
        rotation = _rotation(name, group, days, ranks, previous, tags)
        change = ''
        if streak is not None:
            prior = days[1][2][name]
            change = (f'同成分东财净额 {report._yi(prior["net_yuan"])} → {report._yi(net)}，'
                      f'净入家数 {prior["inflow"]} → {item["inflow"]}')
            if prior['net_yuan'] * net < 0:
                tags.append('跨日转净出' if net < 0 else '跨日转净入')
            if len(group) > 1:
                leader_change = _leaders(previous.loc[group.index], group, 'net_main', '净入第一')
                if leader_change:
                    change += '，' + leader_change
        if top and top['flipped']:
            tags.append('剔除第一股后反向')
        conflict = None
        if net is not None and median is not None and item['priced'] == item['n']:
            conflict = net * median < 0
            if conflict:
                tags.append('价资背离')
        if item['priced'] == item['n'] and item['n'] > 1:
            if top and top['rest_up'] * 2 > top['rest_priced'] and top['rest_inflow'] * 2 > item['n'] - 1:
                tags.append('剔除后上涨与净入均过半')
        if item['covered'] == item['n'] and item['priced'] == item['n'] and median is not None:
            if (item['inflow'] - item['outflow']) * median < 0:
                tags.append('中位数上涨但净出家数更多' if median > 0 else '中位数下跌但净入家数更多')
        sectors[name] = dict(item, leader=top, conflict=conflict, streak=streak, continuity=continuity,
                             tags=tags, source=close.source, rotation=rotation, flow_change=change, **split)

    def priority(name):
        item = sectors[name]
        return ('价格退潮风险' not in item['tags'], not (item['leader'] and item['leader']['flipped']),
                not item['conflict'], -item['n'], name)

    for name in sorted(sectors, key=priority):
        item = sectors[name]
        row = dict(title=' · '.join([name, *item['tags']]), detail=_describe(item),
                   members=sorted(groups[name]))
        if item['leader']:
            row['code'] = item['leader']['code']
        rows.append(row)
    totals = sum(item['net_yuan'] is not None for item in sectors.values())
    summary = f'{day} 收盘回看，{len(rows)} 个行业，{totals} 个可核净额。'
    if ranks:
        fading = sum('价格退潮风险' in item['tags'] for item in sectors.values())
        warming = sum('价格回暖' in item['tags'] for item in sectors.values())
        summary += f'较上日 {len(ranks)} 个行业可比，{warming} 个价格回暖，{fading} 个有价格退潮风险。'
    if totals:
        flips = sum(1 for item in sectors.values() if item['leader'] and item['leader']['flipped'])
        conflicts = sum(item['conflict'] is True for item in sectors.values())
        summary += f'剔除同向第一股后 {flips} 个反向，涨跌中位数与净额背离 {conflicts} 个。'
    else:
        summary += '仅看价格与可核个股分布，资金连续性待核。'
    if totals < len(rows) and close.ok and close.source == '东财':
        gaps.append(f'{len(rows)-totals} 个行业缺完整分类或资金，未合计净额。')
    result['sources'].append('按成分相同且报价齐全的多股行业比较涨跌中位数。由正转负且上涨家数减少提示价格退潮风险，反向为回暖。')
    result['sources'].append('午后按同源收盘减午间，零值不算反向。资金分布无法确认机构身份或跨行业转移。')
    result['summary'] = summary
    return result
