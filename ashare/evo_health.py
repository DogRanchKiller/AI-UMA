"""进化中心只读成绩单。按研究、复核和运行各自的可见日期截断。"""
from collections import Counter, defaultdict
from datetime import date, datetime
import json
import re

from . import exchange_calendar, paths, run_status, study_trend, web_research
from .lab.review import ROLES


AUDIT = 'data/review/盲评与成交复核.json'
BAD = (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, EOFError)


def _date(value):
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError('需要 YYYY-MM-DD')
    return value


def _counts(row, *keys):
    values = [row[k] for k in keys]
    if any(type(v) is not int or v < 0 for v in values):
        raise ValueError('计数或费用待核')
    return values


def _finding(out, area, title, detail, source, priority=2, kind=None):
    out['findings'].append(dict(area=area, title=title, detail=detail, source=source, priority=priority))
    if kind:
        out['cases'].append(dict(kind=kind, title=title, detail=detail, source=source))


def _close(day, out):
    groups = defaultdict(Counter)
    invalid = 0
    for file in sorted((paths.DATA/'ai-runs').glob('????-??-??/close-*.json')):
        stamp = file.parent.name
        if stamp > day:
            continue
        try:
            target = exchange_calendar.next_session(date.fromisoformat(_date(stamp)))
            item = web_research._record(file, stamp, str(target) if target else None)
            if item['at'][:10] > day:
                continue
            if item['at'] < stamp + ' 15:00:00':
                raise ValueError
            # 旧收评只有请求名，不能据此确认实际返回模型或费用。
            model = json.loads(file.read_bytes()).get('config', {}).get('model')
            if not isinstance(model, str) or not re.fullmatch(r'(?:gpt-|claude-|gemini-|deepseek-|qwen-|o[134])[\w.-]{0,48}', model, re.I):
                model = '名称待核'
            group = groups[model]
            group['事前' if item['prospective'] else '回顾'] += 1
            review = item.get('review')
            if review and review['at'][:10] <= day:
                group['复核'] += 1
                group['失效'] += int(review['hit'])
        except BAD:
            invalid += 1
    if invalid:
        out['gaps'].append(f'收评原件时间或内容待核 {invalid} 份，已排除。')
    total = Counter()
    for model, group in groups.items():
        total.update(group)
        out['models'].append({'模型': f'{model}（请求名）', '任务': '收盘研究', '事前': group['事前'],
                              '回顾': group['回顾'], '次日复核': group['复核'], '触发失效': group['失效'], '费用': '待核'})
    if groups:
        text = f"事前 {total['事前']}，回顾 {total['回顾']}，次日已核 {total['复核']}，触发失效 {total['失效']}"
        out['scores']['AI 收评'] = text
        out['gaps'].append('收评只核对次日涨跌家数差，实际模型身份和调用费用缺凭证。')
        if total['事前'] > total['复核']:
            _finding(out, 10, '收评仍有待核项', text, 'data/ai-runs')


def _blind(report, out):
    groups = defaultdict(Counter)
    for stage in ('开发', '验证'):
        panel = report['panels'].get(stage, {})
        if any(_date(c['date']) > report['day'] for c in panel.get('cases', [])):
            raise ValueError
        for key, row in panel.get('metrics', {}).items():
            _, task, horizon, _, name = key.split(' / ')
            if name not in ROLES or not re.fullmatch('[一-龥]{1,16}', task) or not re.fullmatch('[0-9]{1,3}', horizon):
                raise ValueError
            fields = ('total', 'covered', 'missing', 'errors', 'checked', 'correct', 'scored', 'wrong')
            n, covered, missing, errors, checked, correct, scored, wrong = _counts(row, *fields)
            if max(covered, errors, scored) + missing > n or wrong > scored or correct > checked:
                raise ValueError
            counts = groups[stage, name, task, horizon]
            counts.update({k: row[k] for k in fields})
            if row.get('cost') is None:
                counts['unknown'] += 1
            else:
                counts['cost'] += _counts(row, 'cost')[0]
    if not groups:
        return
    total = Counter()
    for (stage, name, task, horizon), m in groups.items():
        total.update(m)
        direction = '反方不评分' if ROLES[name] == 'challenge' else (
            f"错 {m['wrong']}/{m['scored']}" if m['scored'] else '无可评分结果')
        out['models'].append({'模型': f'{name}（答卷代号）', '任务': f'{stage}盲评 · {task} {horizon}日',
                              '有效/总': f"{m['covered']}/{m['total']}", '缺卷': m['missing'],
                              '事实正确/已核': f"{m['correct']}/{m['checked']}" if m['checked'] else '待核',
                              '方向': direction, '费用': '待核' if m['unknown'] else f"{m['cost']} 分"})
    direction = f"方向错 {total['wrong']}/{total['scored']}" if total['scored'] else '无可评方向结果'
    text = f"{report['day']} 有效答卷 {total['covered']}/{total['total']}，事实错卷 {total['errors']}，{direction}"
    out['scores']['盲评'] = text
    out['scores']['盲评费用'] = ('待核，缺完整费用凭证' if total['unknown'] else f"{total['cost']} 分")
    out['gaps'].append('盲评按答卷代号统计，模型身份和独立性待核。')
    if total['errors'] or total['missing'] or not total['scored']:
        _finding(out, 10, '盲评证据需补核', text, AUDIT, kind='失败' if total['errors'] else None)
    if total['unknown']:
        _finding(out, 14, '盲评成本无法核全', '缺费用凭证，暂不比较模型性价比。', AUDIT)


def _execution(report, out):
    stress = report['stress']
    day = report['day']
    base, trial = stress['base'], stress['stress']
    fills, orders = [], []
    for batch in (base, trial):
        if (_date(batch['curve'][-1]['day']) != day or any(_date(r['day']) > day for r in batch['curve'])):
            raise ValueError
        trades = [r for r in batch['ledger'] if r['action'] != '权益到账']
        orders.append([(r['day'], r.get('code'), r['action'], r['qty']) for r in trades])
        for r in trades:
            qty, filled, cancelled = _counts(r, 'qty', 'filled', 'cancelled')
            if _date(r['day']) > day or not qty or filled + cancelled != qty:
                raise ValueError
        fills.append(sum(r['cancelled'] == 0 for r in trades))
    if orders[0] != orders[1]:
        raise ValueError
    if not trades:
        return
    diff = stress['difference']
    if type(diff) is not int or diff != trial['curve'][-1]['equity'] - base['curve'][-1]['equity']:
        raise ValueError
    text = f'{day} 共 {len(trades)} 单，原模拟全成 {fills[0]}，一手限量逆向一档全成 {fills[1]}，权益差 {diff/100:+.2f} 元'
    out['scores']['D1 模拟执行'] = text
    out['scores']['模拟交易费用'] = f"原模拟 {_counts(base, 'fees')[0]/100:.2f} 元，压力情景 {_counts(trial, 'fees')[0]/100:.2f} 元"
    exposure = [(r['equity']-r['cash'])/r['equity'] for r in base['curve']
                if type(r['equity']) is int and type(r['cash']) is int and r['equity'] > 0 and 0 <= r['cash'] <= r['equity']]
    if exposure and len(exposure) == len(base['curve']):
        text_risk = f'最高收盘仓位 {max(exposure):.1%}，该仓位同跌 7% 的权益降幅约 {max(exposure)*.07:.2%}（未扣费）'
        out['scores']['D1 模拟仓位风险'] = text_risk
        _finding(out, 7, 'D1 模拟仓位压力', f'截至 {day}，{text_risk}', AUDIT, 1)
    if any(r['action'] in ('清仓', '减仓') and r['cancelled'] for r in trades):
        _finding(out, 8, '模拟减仓受限', '一手限量逆向一档情景有卖单未能全部成交，需核对剩余敞口。', AUDIT)
    if fills[1] < fills[0] or diff < 0:
        _finding(out, 9, '模拟成交受盘口假设影响', text + '。开盘深度未经实测。', AUDIT, kind='策略')


def _trend(day, out):
    latest = max((f.parent.name for f in (paths.DATA/'daily').glob('????-??-??/market.csv')
                  if f.parent.name <= day), default=None)
    if not latest:
        return
    review = study_trend.build(_date(latest)).get('review')
    if not review:
        return
    source = f'data/daily/{latest}/market.csv'
    common = review['common']
    n = common['5']['pairs']
    if n:
        deltas = '、'.join(f"{common[t]['delta']*100:+.2f}" for t in ('5', '10', '15'))
        text = f'截至 {latest} 历史模拟 {n} 股次，延迟 5/10/15 分钟较开盘的 T+1 净收益差 {deltas} 个百分点'
        out['scores']['买入延迟'] = text
        if common['15']['delta'] < 0:
            _finding(out, 5, '延迟 15 分钟入场的历史收益下降', text, 'data/minute', kind='策略')
    eligible = review['delay']['5']['eligible']
    if eligible:
        coverage = '、'.join(f"{review['delay'][t]['valid']}/{eligible}" for t in ('5', '10', '15'))
        out['scores']['个性化覆盖'] = f'常用延迟 5/10/15 分钟有效卖一 {coverage} 股次，仅历史盘口'
        if n < eligible:
            _finding(out, 12, '常用延迟的可比样本有限', f'截至 {latest}，{eligible} 个历史突破股次中，'
                     f'开盘与延迟 5、10、15 分钟均可结算 {n} 股次。本人实际成交待核。', 'data/minute')
    base = review['methods'][study_trend.METHODS[0]]
    if base['pairs']:
        text = (f"截至 {latest} 历史模拟，突破次日入场、第五日退出（跌停顺延）{base['pairs']} 股次，"
                f"按收盘浮盈算平均回吐 {base['giveback']*100:.2f} 个百分点，盈转亏 {base['reversed']} 次")
        out['scores']['止盈与卖出回吐'] = text
        if base['reversed']:
            _finding(out, 6, '复核浮盈转亏的退出时机', text, source, kind='失败')
    wait = review['methods'][study_trend.METHODS[2]]
    if wait['missed']:
        out['cases'].append(dict(kind='遗漏', title='历史模拟等待回踩', source=source,
                                 detail=f"以突破次日入场为对照，未入场错过盈利 {wait['missed']} 次，避开亏损 {wait['avoided']} 次。"))


def _knowledge(day, out):
    stocks, complete = set(), set()
    invalid = 0
    for file in (paths.DATA/'scout-reviews').glob('????-??-??/s[hz]*.json'):
        stamp = file.parent.name
        if stamp >= day:
            continue
        try:
            row = json.loads(file.read_bytes())
            recorded = web_research._time(row['recorded'])[:10]
            if recorded > day:
                continue
            code = row['code']
            if (_date(stamp) >= recorded or not re.fullmatch(r'(sh60|sz00)\d{4}', code)
                    or not file.name.startswith(code+'-') or not re.fullmatch('[0-9a-f]{64}', row['digest'])):
                raise ValueError
            stocks.add((stamp, code))
            if all(isinstance(row.get(k), str) and row[k].strip() for k in ('finding', 'counter', 'verify')):
                complete.add((stamp, code))
        except BAD:
            invalid += 1
    if stocks:
        out['scores']['知识覆盖'] = f'个股事后复盘含判断、反证和待核条件 {len(complete)}/{len(stocks)} 股次，仅核字段'
        _finding(out, 11, '个股事后研究覆盖', out['scores']['知识覆盖'] + '，内容质量和事前可用性待核。',
                 'data/scout-reviews', 1)
    if invalid:
        out['gaps'].append(f'个股研究日期或回执格式待核 {invalid} 份。')


def _runs(day, out):
    counts = Counter()
    errors = []
    names = {'auction': '竞价', 'midday': '午间', 'close': '盘后'}
    for row in run_status.runs():
        try:
            end = datetime.fromisoformat(row['end'])
            if end.date().isoformat() > day or row.get('day') and _date(row['day']) > day:
                continue
            result = row['result']
            if row['start'] > end or row['cmd'] not in names or result not in ('ok', 'error', 'skip'):
                continue
            counts[result] += 1
            if result == 'error':
                errors.append((end, names[row['cmd']]))
        except BAD:
            continue
    if counts:
        n = counts['ok'] + counts['error']
        rate = f"成功 {counts['ok']}/{n}（{counts['ok']/n:.1%}）" if n else '无已执行样本'
        out['scores']['运行稳定性'] = f"竞价、午间、盘后按记录次数，{rate}，另跳过 {counts['skip']} 次"
        out['scores']['软件故障'] = f'已记录任务失败 {len(errors)} 次'
        if errors:
            at, name = max(errors)
            _finding(out, 13, '历史任务失败', f'共 {len(errors)} 次，最近一次为 {at:%Y-%m-%d %H:%M} {name}任务，原因待核。',
                     'data/runs.jsonl', kind='故障')


def _checks(day, out):
    data = json.loads((paths.DATA/'automation/latest.json').read_bytes())
    if _date(data['day']) > day:
        return
    checks = [c['ok'] for c in data['checks'].values() if isinstance(c, dict) and type(c.get('ok')) is bool]
    if checks:
        text = f"{data['day']} 通过 {sum(checks)}/{len(checks)} 项"
        if not all(checks):
            text += '，未通过原因待核'
        out['scores']['自动巡检'] = text
        if not all(checks):
            _finding(out, 14, '巡检存在未通过项', text, 'data/automation/latest.json', 1)


def inspect_day(day: str) -> dict:
    """汇总截至北京时间指定日的本机记录，历史重放和模拟单列。"""
    _date(day)
    scores = {name: '待核，缺截止日内可用样本' for name in (
        'AI 收评', '盲评', '盲评费用', '买入延迟', '止盈与卖出回吐', 'D1 模拟仓位风险',
        'D1 模拟执行', '模拟交易费用', '知识覆盖', '个性化覆盖', '软件故障', '运行稳定性', '自动巡检')}
    out = dict(scores=scores, models=[], findings=[], cases=[], gaps=['本人实际延迟、实盘成交与盈亏待核。'])
    for name, inspect in [('AI 收评', _close), ('突破回放', _trend), ('知识覆盖', _knowledge),
                          ('运行记录', _runs), ('自动巡检', _checks)]:
        try:
            inspect(day, out)
        except BAD:
            out['gaps'].append(f'{name}缺档或字段异常，待核。')
    try:
        report = json.loads((paths.DATA/'review/盲评与成交复核.json').read_bytes())
        if _date(report['day']) <= day:
            if report.get('issues'):
                out['gaps'].append('盲评与模拟复核存在待核项。')
            for name, inspect in [('盲评', _blind), ('D1 模拟', _execution)]:
                try:
                    inspect(report, out)
                except BAD:
                    out['gaps'].append(f'{name}缺档或字段异常，待核。')
    except BAD:
        out['gaps'].append('缺可读取的盲评与成交复核报告。')
    return out
