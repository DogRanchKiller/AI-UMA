"""金融数据核查。只读当日及此前原档，区分历史重算、到点回执和收盘模型输入。"""
import csv
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import math
import re

import pandas as pd

from . import board, exchange_calendar, flow_audit, paths, scout_archive, sources
from .lab import flow_events


BJ = timezone(timedelta(hours=8))
BAD_RECORD = (OSError, ValueError, TypeError, KeyError, AttributeError)
DAILY = ('market.csv', 'source.txt', 'summary.json', 'midday.csv', 'midday_source.txt', 'midday.sha256')


def _coverage(batch, dated=True):
    issue = batch.issue if dated else '午间缺日期凭据'
    return dict(source=batch.source, eligible=len(batch.rows) or None,
                collected=batch.count + batch.rejected if batch.source in ('新浪', '东财') else None,
                verified=None if issue else batch.count, rejected=batch.rejected, issue=issue)


def _split(audit):
    day, close, noon = audit.day, audit.close, audit.noon
    folder = paths.day_dir(day)
    dated = noon.rows.empty or 'trade_date' in noon.rows or (folder / 'midday.sha256').is_file()
    item = dict(day=day, close=_coverage(close), noon=_coverage(noon, dated), split=None,
                board_total=(audit.board_total or None) if close.count == len(close.rows) else None,
                issue=audit.reason)
    if not dated:
        item['issue'] = item['noon']['issue']
    if not dated or close.issue or noon.issue or close.source != noon.source:
        return item, pd.DataFrame(), {}

    end = close.rows
    first = noon.rows.reindex(end.index)
    paired = end.net_main.notna() & first.net_main.notna()
    invalid = sources.invalid_splits(end[paired], first[paired])
    for code in end.index[paired & end.amount.eq(first.amount)]:
        invalid[code] = '午后无新增成交额'
    valid = paired & ~end.index.isin(invalid)
    amounts = end.loc[valid, ['name', 'net_main']].copy()
    amounts['am'] = first.loc[valid, 'net_main']
    amounts['pm'] = (amounts.net_main - amounts.am).round(2)
    # batch 已把超额和缺值都置空。仅有剔除时回查原值，避免把超额归为未采到。
    for batch, name in ((noon, 'midday.csv'), (close, 'market.csv')):
        if not batch.rejected:
            continue
        raw = sources.saved_table(folder / name, require_date=batch is close)
        if raw is not None:
            net = pd.to_numeric(raw.set_index('code').net_main, errors='coerce')
            for code in end.index.intersection(batch.rows.index[batch.rows.net_main.isna()]):
                if pd.notna(net.get(code)):
                    invalid[code] = '累计净额与成交额不符'
    for code in end.index[~paired]:
        invalid.setdefault(code, '缺午间记录' if code not in noon.rows.index else '缺净额')
    counts = dict(Counter(invalid.values()))
    item.update(split=len(amounts), missing=len(end) - len(amounts),
                reversed=int((amounts.am * amounts.pm < 0).sum()),
                reasons=counts, issue='，'.join(f'{k} {v} 只' for k, v in counts.items()))
    return item, amounts, invalid


def _example(day, close, amounts, report):
    # 按当日原名单顺序举例，金额从原档重算，不采信名单里预填的分段。
    picks = paths.day_dir(day) / 'picks.csv'
    if not amounts.empty:
        code = amounts.index[0]
        if picks.is_file():
            try:
                with picks.open(encoding='utf-8-sig', newline='') as src:
                    code = next((r['code'] for r in csv.DictReader(src) if r['code'] in amounts.index), code)
                report['sources'].append(f'daily/{day}/picks.csv（仅选样）')
            except (OSError, ValueError, KeyError, csv.Error):
                report['gaps'].append('当日名单读取失败，样例按快照顺序。')
        row = amounts.loc[code]
        report['example'] = dict(code=code, am=round(float(row.am), 2), pm=float(row.pm),
                                 total=round(float(row.net_main), 2))
        report['rows'].append(dict(title=f'{row["name"]} · {close.source}分段', code=code,
                                   detail=f'上午 {row.am:+,.2f} 元，午后 {row.pm:+,.2f} 元，全天 {row.net_main:+,.2f} 元。'))


def _isolation_rows(audit, report):
    close, noon = audit.close, audit.noon
    for code, reason in report['isolated'].items():
        net = close.rows.at[code, 'net_main']
        am = noon.rows.net_main.get(code)
        first = f'{am:+,.2f} 元' if pd.notna(am) else '待核'
        total = f'{net:+,.2f} 元' if pd.notna(net) else '待核'
        report['rows'].append(dict(title=f'{close.rows.at[code, "name"]} {code[2:]} · 分段隔离', code=code,
                                   detail=f'{reason}。上午 {first}，全天 {total}。午后方向与依赖分段的判断待核。'))
    if not close.rows.empty or noon.issue or not noon.rejected:
        return
    raw = sources.saved_table(paths.day_dir(audit.day) / 'midday.csv')
    if raw is not None:
        net = pd.to_numeric(raw.set_index('code').net_main, errors='coerce')
        for code in noon.rows.index[noon.rows.net_main.isna() & net.reindex(noon.rows.index).notna()]:
            report['rows'].append(dict(title=f'{noon.rows.at[code, "name"]} {code[2:]} · 午间隔离', code=code,
                                       detail='累计净额与成交额不符，午间方向待核。'))


def _cross_check(day, close, report):
    if close.issue or not close.count:
        return
    folder = paths.DATA / 'research' / 'flow_257' / 'ftshare'
    label, other = flow_events._ft(folder, day, '1530')
    net = close.rows.net_main
    other = other.reindex(net.index)
    valid = net.notna() & other.abs().le(close.rows.amount)
    signs = net[valid] * other[valid]
    if not label or signs.empty:
        report['gaps'].append('缺同日可比的 FTShare 15:30 资金样本，个股金额校验仅用本档成交额。')
        return
    same, opposite = int(signs.gt(0).sum()), int(signs.lt(0).sum())
    report['cross_check'] = dict(source=label, paired=len(signs), same=same, opposite=opposite,
                                 zero=int(signs.eq(0).sum()))
    report['sources'].append(f'research/flow_257/ftshare/{day}-1530.json.gz')
    report['rows'].append(dict(title=f'{close.source}与{label} · 收盘方向',
                               detail=f'{len(signs)} 只可比，同向 {same} 只，反向 {opposite} 只，含零 {int(signs.eq(0).sum())} 只。不同口径不互补净额。'))
    for code in signs[signs.lt(0)].index:
        report['rows'].append(dict(title=f'{close.rows.at[code, "name"]} · 来源分歧', code=code,
                                   detail=f'{close.source} {net[code]:+,.2f} 元，{label} {other[code]:+,.2f} 元，方向待核。'))


def _receipts(day, report):
    root = paths.DATA / 'wt' / 'finance-1217' / 'data' / 'watch-test' / 'live' / day
    versions = report['versions']
    for stage, title in [('noon', '午间'), ('close', '收盘'), ('final', '终版')]:
        files = list(root.glob(f'{stage}-*.json'))
        if len(files) != 1:
            reason = '缺失' if not files else '有多个版本待核'
            report['gaps'].append(f'金融中心{title}实采回执{reason}。')
            continue
        file = files[0]
        try:
            data = file.read_bytes()
            receipt = json.loads(data)
            at = datetime.fromisoformat(receipt['checked_at'])
            if (file.stem != f'{stage}-{sha256(data).hexdigest()}' or receipt['mode'] != 'live'
                    or receipt['day'] != day or receipt['stage'] != stage or at.tzinfo is None
                    or str(at.astimezone(BJ).date()) != day):
                raise ValueError
            inputs = receipt['daily']['files']
            names = DAILY[3:] if stage == 'noon' else DAILY
            digests = {name: inputs[f'{day}/{name}'] for name in names}
            if not all(re.fullmatch('[a-f0-9]{64}', digest) for digest in digests.values()):
                raise ValueError
            previous = report['history'][1]['day']
            if (receipt['previous'] != previous or receipt['previous_market'] !=
                    sha256((paths.day_dir(previous) / 'market.csv').read_bytes()).hexdigest()):
                raise ValueError
            issues = receipt['issues']
            if not isinstance(issues, list) or not all(isinstance(v, str) for v in issues):
                raise ValueError
            split = receipt['daily']['splits']['new_valid'] if stage != 'noon' else None
            if split is not None and (type(split) is not int or split < 0):
                raise ValueError
            changed = [name for name in names if digests[name] != report['digests'].get(name)]
            if not changed and stage != 'noon' and split != report['history'][0]['split']:
                report['gaps'].append(f'{title}回执与当前分段核验数量不符。')
        except (*BAD_RECORD, IndexError):
            report['gaps'].append(f'金融中心{title}回执、原档版本或前收衔接待核。')
            continue
        report['sources'].append(f'金融中心 live/{day}/{file.name}')
        versions[stage] = dict(at=at.astimezone(BJ).isoformat(), digests=digests, split=split, changed=changed)
        if changed:
            report['gaps'].append(f'{title}封存与现档不符（{"、".join(changed)}），旧版单独保留，依赖旧值的判断待核。')
            continue
        report['receipts'][stage] = dict(at=at.astimezone(BJ).isoformat(), issues=issues)
        if issues:
            report['gaps'].append(f'金融中心{title}原档相符，回执有告警（{", ".join(issues)}）。')
    first, last = versions.get('close'), versions.get('final')
    if first and last and first['at'] < last['at']:
        changes = [name for name in DAILY if first['digests'][name] != last['digests'][name]]
        note = '、'.join(changes) + ' 摘要变化' if changes else '午间、收盘及来源摘要一致'
        counts = ' → '.join(f'{v["split"]} 只' if v['split'] is not None else '待核' for v in (first, last))
        report['rows'].append(dict(title='收盘与终版 · 同日封存对照',
                                   detail=f'{first["at"][11:16]} → {last["at"][11:16]}，{note}，可拆 {counts}。'))
    else:
        report['gaps'].append('缺按时序可比的同日收盘与终版回执。')


def _revision_rows(day, audit, amounts, report):
    # seal 中 net 与 pm 是当时通过核验的元值，不能用回放或今天的午间档重建旧方向。
    seals = []
    for file in (paths.DATA / 'scout' / day).glob('*/scan.json'):
        try:
            record = scout_archive.load(day, file.parent.name)
            if record['mode'] != 'seal':
                continue
            source = record['sources']
            hashes = {k: source[f'daily/{day}/{k}'] for k in DAILY}
            scan = record['scan']
            if (not all(re.fullmatch('[a-f0-9]{64}', v) for v in hashes.values())
                    or not isinstance(scan['universe'], dict) or scan['flow_source'] not in ('新浪', '东财')):
                raise ValueError
            seals.append((datetime.fromisoformat(record['at']).astimezone(BJ), record, hashes))
        except BAD_RECORD:
            report['gaps'].append('初筛封存时间、版本或来源待核，未用作旧值。')
    if not seals:
        report['gaps'].append('缺同日逐股旧版，无法还原修订前金额与方向。事后重演不作旧版。')
        return

    close = audit.close
    versions = sorted(seals, key=lambda entry: entry[0])
    for i, (at, record, hashes) in enumerate(versions):
        scan = record['scan']
        report['sources'].append(f'scout/{day}/{record["version"]}/scan.json · {at:%H:%M:%S}')
        if i + 1 < len(versions):
            later, updated, newer = versions[i + 1]
            if later <= at:
                report['gaps'].append('同一时刻封存了多个版本，先后待核。')
                continue
            new_scan = updated['scan']
            next_source = new_scan['flow_source']
            label = later.strftime('%H:%M:%S')
        else:
            newer = report['digests']
            next_source = close.source
            label = '现档重算'
            new_scan = None
        if hashes == newer:
            report['rows'].append(dict(title='同日资金封存', detail=f'{at:%H:%M:%S} 与{label}来源及原档摘要一致。'))
            continue
        if next_source != scan['flow_source'] or any(hashes[k] != newer.get(k) for k in ('source.txt', 'midday_source.txt')):
            report['gaps'].append(f'{at:%H:%M:%S} 至{label}资金来源变化或缺失，暂停跨版本方向对照。')
            continue
        changes = 0
        for code, old in scan['universe'].items():
            if not board.is_main(code) or not isinstance(old, dict):
                continue
            if new_scan is not None:
                current = new_scan['universe'].get(code, {})
                net, pm = current.get('net'), current.get('pm')
            else:
                net = close.rows.net_main.get(code) if not close.issue else None
                net = float(net) if pd.notna(net) else None
                pm = float(amounts.at[code, 'pm']) if code in amounts.index else None
            values = (old.get('net'), old.get('pm'), net, pm)
            if any(v is not None and (type(v) not in (int, float) or not math.isfinite(v)) for v in values):
                report['gaps'].append(f'{code} 封存金额异常，方向待核。')
                continue
            before, after = _amounts(*values[:2]), _amounts(*values[2:])
            if before == after:
                continue
            changes += 1
            previous_pm, revised_pm = before['pm'], after['pm']
            if previous_pm is None or revised_pm is None:
                impact = '分段依据缺失或恢复，方向待核'
            elif previous_pm * revised_pm < 0:
                impact = '午后由净流入转为净流出' if revised_pm < 0 else '午后由净流出转为净流入'
            elif (previous_pm == 0) != (revised_pm == 0):
                impact = '午后方向与零值发生切换'
            else:
                impact = '金额有变，午后方向未变'
            company = record.get('companies', {}).get(code, {})
            cited = any(isinstance(t, str) and '同源下午' in t for t in company.get('why', []))
            plan = '原 D1 预案引用午后资金，暂停沿用并复核' if cited else '依赖旧值的判断待复核，未确认预案引用'
            report['revisions'].append(dict(code=code, original=before, revised=after, impact=impact,
                                            version=record['version'], to=label, plan_cited=cited))
            report['rows'].append(dict(code=code, title=f'{old.get("name", "")} {code[2:]} · 资金修订',
                                       detail=f'{at:%H:%M:%S} 原值{_format_amounts(before)}。{label}修订值{_format_amounts(after)}。{impact}。{plan}。'))
        report['rows'].append(dict(title='同日版本影响', detail=f'{at:%H:%M:%S} 至{label}，原覆盖中 {changes} 只金额或可核状态有变。只复核受影响依据，其余股票可继续独立研究。'))


def _amounts(net, pm):
    if net is None:
        return dict(am=None, pm=None, total=None)
    return dict(am=round(net - pm, 2) if pm is not None else None,
                pm=round(pm, 2) if pm is not None else None, total=round(net, 2))


def _format_amounts(values):
    return '、'.join(name + (f'{value:+,.2f} 元' if value is not None else '待核')
                    for name, value in zip(('上午', '午后', '全天'), values.values()))


def _model_inputs(day, report):
    for file in sorted((paths.DATA / 'ai-runs' / day).glob('close-*.json')):
        try:
            data = file.read_bytes()
            record = json.loads(data)
            packet, answer = record['packet'], record['answer']
            stamp = datetime.fromisoformat(record['at'])
            at = stamp.astimezone(BJ)
            forward = record['prospective']
            # 只投影收盘任务约定的公开盘面字段，运行配置和模型回答不作输入证据。
            facts = packet['facts']
            if (stamp.tzinfo is None or packet['date'] != day or answer['date'] != day
                    or set(packet) != {'date', 'facts'} or type(forward) is not bool
                    or not all(isinstance(answer[k], str) and answer[k].strip() for k in ('summary', 'counter', 'verify'))
                    or at.strftime('%Y-%m-%d %H:%M') < day + ' 15:00'
                    or (forward and (str(at.date()) != day or at.strftime('%H:%M') >= '21:38'))
                    or not re.fullmatch(r'收盘上涨(?: \d+ 家|未取到)，下跌(?: \d+ 家|未取到)，涨停(?: \d+ 家|未取到)，'
                                        r'炸板(?: \d+ 家|未取到)，跌停(?: \d+ 家|未取到)。(?:炸板率 \d+\.\d%。)?'
                                        r'主板主力合计(?:未核实| [+-]\d+\.\d 亿元)。', facts)):
                raise ValueError
        except BAD_RECORD:
            report['gaps'].append('有收盘模型原件日期、字段或回执待核，未计入。')
            continue
        report['sources'].append(f'ai-runs/{day}/{file.name} · packet')
        report['model_inputs'].append(dict(at=at.isoformat(), prospective=forward, facts=facts,
                                           sha256=sha256(data).hexdigest(), stock_flows=False))
        report['rows'].append(dict(title=f'收盘 AI · {"当日记录" if forward else "仅回顾"} {at:%m-%d %H:%M}',
                                   detail=f'{facts}输入未含个股资金或早午分段。'))
    if not any(r['prospective'] for r in report['model_inputs']):
        report['gaps'].append('未见当日有效的事前收盘 AI 输入回执。')


def build(day: str) -> dict:
    report = dict(day=day, summary='交易日期待核', rows=[], gaps=[], sources=[], history=[],
                  digests={}, receipts={}, versions={}, revisions=[], model_inputs=[], cross_check=None, example=None)
    gaps, rows = report['gaps'], report['rows']
    try:
        when = date.fromisoformat(day)
    except (ValueError, TypeError):
        when = None
    if str(when) != day or not when or not exchange_calendar.is_session(when):
        gaps.append('非交易日、日期格式错误或日历未覆盖。')
        return report

    folder = paths.day_dir(day)
    report['digests'] = {name: sha256((folder / name).read_bytes()).hexdigest()
                         for name in DAILY if (folder / name).is_file()}
    if report['digests']:
        report['sources'].append(f'daily/{day}/' + '、'.join(report['digests']))
    audits = flow_audit.history(day, 0, limit=5)
    for audit in audits:
        item, amounts, invalid = _split(audit)
        report['history'].append(item)
        if audit.day == day:
            report['isolated'] = invalid
            _example(day, audit.close, amounts, report)
            current_amounts = amounts
    current = report['history'][0]
    close, noon = current['close'], current['noon']
    for title, batch in [('午间', noon), ('收盘', close)]:
        if batch['issue']:
            gaps.append(batch['issue'])
        if batch['verified'] is not None:
            rows.append(dict(title=f'{title} · {batch["source"]}个股资金',
                             detail=f'样本 {batch["eligible"]} 只，采到净额 {batch["collected"]} 只，核实 {batch["verified"]} 只，成交额核验剔除 {batch["rejected"]} 只。'))
    if current['split'] is not None:
        rows.append(dict(title='早午同源核验', detail=f'可拆 {current["split"]} 只，早午反向 {current["reversed"]} 只。午后按收盘累计减午间累计。'))
        if current['missing']:
            gaps.append(f'{current["missing"]} 只缺有效分段，{current["issue"]}。')
    if not current['board_total']:
        gaps.append('主板主力合计未核实，个股样本不加总。')
    else:
        rows.append(dict(title='主板主力合计', detail=current['board_total']))
    history = report['history']
    breaks = [f'{r["day"][5:]} {r["issue"] or "无可拆样本"}' for r in history if not r['split']]
    if breaks:
        gaps.append('分段中断，' + '、'.join(breaks) + '。')
    rows.append(dict(title=f'最近 {len(history)} 个交易日 · 原档回看',
                     detail='，'.join(f'{r["day"][5:]} 可拆 {r["split"]} 只' if r['split'] is not None else f'{r["day"][5:]} 待核' for r in history)))
    report['sources'].append(f'daily/{history[-1]["day"]} 至 {day} 午间、收盘与来源摘要')
    _receipts(day, report)
    _revision_rows(day, audits[0], current_amounts, report)
    _model_inputs(day, report)
    _isolation_rows(audits[0], report)
    _cross_check(day, audits[0].close, report)
    coverage = f'收盘资金核实 {close["verified"]}/{close["eligible"]} 只' if close['verified'] is not None else close['issue']
    split = f'早午可拆 {current["split"]} 只' if current['split'] is not None else '早午分段待核'
    model = '收盘 AI 仅收到主板汇总' if any(r['prospective'] for r in report['model_inputs']) else '缺当日收盘 AI 输入凭据'
    report['summary'] = f'{day} {coverage}，{split}。{model}。'
    return report
