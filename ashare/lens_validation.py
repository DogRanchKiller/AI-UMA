"""决策页的离线研究核对。只读已有报告与登记账，不重新训练或结算。"""
import json
import math
from datetime import date, datetime

import pandas as pd

from . import frozen, lens_identity, method_study, paths
from .lab import iteration, promotion
from .lab.__main__ import version as model_version


def _day(value):
    return date.fromisoformat(value).isoformat()


def _number(value, unit='%'):
    if value is None or not math.isfinite(value):
        return '—'
    return f'{value:+.2f}{unit}'


def _json(path):
    with path.open(encoding='utf-8-sig') as file:
        return json.load(file)


def _table(title, columns, rows, note):
    return dict(title=title, columns=columns, rows=rows, note=note)


def _methods(study, day):
    if (study.get('version') != method_study.VERSION or _day(study['end']) > day
            or len(study['methods']) != 3):
        raise ValueError('研究版本或截止日不符')
    rows = []
    for name, method in zip(('短线接力', '波段趋势', '均值回归'), study['methods']):
        t = method['total']
        if t['days'] and _day(t['last']) > study['end']:
            raise ValueError('结算样本范围不符')
        gap = t.get('gap')
        rows.append([name, t['days'], f"{t['done']}/{t['n']}", f"{t['blocked']}/{t['pending']}",
                     _number(t.get('net')), _number(t.get('base')), _number(gap, ' 点'),
                     _number(t.get('trimmed'), ' 点'), _number(t.get('spaced'), ' 点'),
                     _number(gap - .20 if gap is not None else None, ' 点')])
    choices = sum(len(m['choices']) for m in study['methods'])
    return _table('逐年样本外验证', ['方法', '配对日', '结算 / 信号股次', '未买 / 待卖或缺数', '方法净均',
                  '同日全样本', '差值', '去最好5%日后', '隔开持有期', '单边受压后差值'], rows,
                  f"截至 {study['end']}，三种方法共 {choices} 个候选期限。每年只用之前年份选期限。"
                  f"往返成本 {study['cost']:.2f}%，按日等权。压力情景仅给方法额外扣买卖各 0.10 个百分点，"
                  '与基准同等加费时差值不变。滑点为假设，实际盘口冲击未知。')


def _frozen(day):
    spec = frozen.load()
    if not spec or not _day(spec['history_through']) <= _day(spec['date']) <= day:
        raise ValueError('冻结日期不符')
    record = _json(paths.DATA / 'frozen_impl.json')
    ev = frozen.evaluation(spec)
    if max(_day(record['written_at'][:10]), _day(ev['registered'])) > day:
        raise ValueError('登记尚不可用')
    changed = []
    approved = []
    for group, current in frozen._fingerprint().items():
        original = record[group]
        for key in sorted(current.keys() | original.keys()):
            if original.get(key) != current.get(key):
                if group == 'code' and key in frozen.APPROVED_CHANGES and current.get(key) == frozen.APPROVED_CHANGES[key][0]:
                    approved.append(key)
                else:
                    changed.append(key)
    ledger = pd.read_csv(paths.DATA / 'frozen_track.csv', dtype={'date': str, 'sold': str})
    # 账本会原位更新，包括没有 sold 日期的「未触发」。历史页不能仅过滤信号日再照用最终状态。
    if any(_day(d) > day for d in set(ledger.date) | set(ledger.sold.dropna())):
        raise ValueError('缺该截止日的账本快照')
    done = ledger[ledger.status.eq('已结算')]
    if ((done.sold.isna() | done.sold.le(done.date)).any() or not done.ret.map(math.isfinite).all()
            or ledger.duplicated(['date', 'id', 'side', 'code']).any()):
        raise ValueError('结算记录或唯一键不符')
    results = frozen.verdict(spec, ledger)
    rows = []
    for rule in spec['rules']:
        item = results[rule['id']]
        state = '暂停，计算指纹未核准' if changed else item['status']
        rows.append([f"规则 {rule['id']}", '通过' if rule['stable'] else '未通过',
                     f"{item['n_pair']}/{ev['min_paired_days']}", f"{item['n_trades']}/{ev['min_list_trades']}",
                     _number(item['paired_day_difference'] * 100, ' 点'),
                     _number(item['paired_lower_bound'] * 100, ' 点'), state])
    alpha = ev['one_sided_alpha'] / ev['comparisons']
    note = (f"{spec['date']} 登记，账本有 {ledger.loc[ledger.side.eq('calendar'), 'date'].nunique()} 个市场日。"
            f"相对同日随机，{ev['comparisons']} 条共同校正，每条单侧显著性水平 {alpha:.2%}。"
            '该校正仅覆盖冻结清单，探索阶段全部试验的误报率未知。')
    if changed or approved:
        note += f'与冻结原版相比，已授权指纹变化 {len(approved)} 项，未核准 {len(changed)} 项。'
    return _table('冻结后配对验证', ['冻结做法', '历史筛查', '配对日 / 门槛', '成交 / 门槛',
                  '同日差', '校正后下界', '登记评估'], rows, note)


def _forward_rows(entry, field, day):
    rows = {}
    for signal, row in entry[field].items():
        if not entry['registered'] < _day(signal) <= day or _day(row['settled']) > day:
            continue
        locked = datetime.fromisoformat(row['lock']['at'])
        if locked.tzinfo is None:
            raise ValueError('锁定时间缺时区')
        locked = locked.astimezone(iteration._CHINA)
        if (locked.date().isoformat() != signal or locked.hour < 15
                or not signal < _day(row['end']) <= row['settled']
                or row.get('date', signal) != signal):
            raise ValueError('锁定或结算时间不符')
        for key in (('model', 'base') if field == 'forward' else ('model', 'base', 'market')):
            if key == 'model' and field == 'settled' and row[key] is None and row['lock']['model'] is None:
                continue  # 三日模型允许事前主动空仓。
            if not math.isfinite(row[key]):
                raise ValueError('结算收益不完整')
        rows[signal] = row
    return rows


def _models(day):
    root = paths.DATA / 'research' / 'model-lab'
    report = _json(root / 'latest.json')
    if _day(report['day']) != day:
        raise ValueError('缺同日模型报告')
    version = report['version']
    stages = report['stages']
    if version != model_version() or version != stages['8']['metrics']['version']:
        raise ValueError('报告与模型源码版本不符')
    known, n = report['coverage']['identity_rows'], report['rows']
    if not 0 <= known <= n or not n:
        raise ValueError('身份统计不符')
    counts = stages['6']['metrics']
    coverage = _table('历史样本可核范围', ['核对项', '数量', '证据缺口'], [
        ['历史时点身份', f'{known:,}/{n:,} 股票日（{known/n:.2%}）', f'{n-known:,} 个身份未知，可能混入历史 ST'],
        ['已退市股票', '缺完整名册', '遗漏家数、收益及幸存者偏差幅度无法估计'],
        ['五日模型结果', f"{counts['model_known']}/{counts['slots']} 个名次可核", '按已知结果平均'],
        ['五日涨幅榜基准', f"{counts['base_known']}/{counts['slots']} 个名次可核", '缺结果的比例可能与模型不同'],
    ], f"{report['start']} 至 {day} 的离线样本覆盖复核。历史身份按当日名称和逐日 ST 标记核对。")
    comparisons = [[r['name'], r['days'], _number(r['model_pct']), _number(r['base_pct']),
                    _number(r['universe_pct']), _number(r['vs_universe_pp'], ' 点'),
                    _number(r['model_pct'] - (.99 * r['universe_pct'] - .10), ' 点')]
                   for r in stages['6']['comparison'] if r['days']]
    historical = _table('五日模型历史重算', ['模型', '共同日', '模型净均', '涨幅榜', '同日全样本', '较全样本', '遗漏情景差值'],
                        comparisons, '假设每天基准中缺失退市股占补全后样本的 1%，这些股票同期净均为 −10%，'
                        '并固定模型名单，仅重算模型与补全基准的差值。占比和回报都是假设，无法据此还原真实退市样本。'
                        '持有期重叠，收益按日等权，未累计复投。'
                        '同一批历史可反复研究，模型登记前的重算只作回顾。')
    rows = []
    for label, filename, field in [('五日岭回归', 'registry.json', 'forward'), ('三日环境选择', 'three-day.json', 'settled')]:
        try:
            book = _json(root / 'versions' / filename)
            entry = book['versions'][version]
            if _day(entry['registered']) > day:
                rows.append([label, '截至当日尚未登记', '—', '—', '—'])
                continue
            if field == 'forward':
                stage = stages['8']['metrics']
                if entry['registered'] != stage['registered'] or stage['replay']:
                    raise ValueError('回放或登记不一致')
                sample = _forward_rows(entry, field, day)
                gate = iteration._gate(sample)
                rows.append([label, gate['verdict'], f"{gate['days']}/20", _number(gate['model_pct']),
                             _number(gate['excess_pp'], ' 点')])
            else:
                if not _day(entry['cutoff']) <= entry['registered'] or entry['registered'] != stages['9']['gate']['registered']:
                    raise ValueError('历史截止或登记不一致')
                f = promotion._stats(_forward_rows(entry, field, day).values())
                past = entry['history']
                if (entry['years'] < 3 or entry['wins'] * 3 < entry['years'] * 2 or past['batches'] < 100
                        or past['trades'] < 50 or not promotion._passed(past)):
                    state = '暂停晋级，历史未达标'
                elif f['batches'] < 30 or f['trades'] < 20:
                    state = '前向样本不足'
                else:
                    state = '可提交人工复核' if promotion._passed(f) else '暂停晋级，前向未达标'
                gap = f['net'] - max(f['base'], f['market']) if f['batches'] else None
                rows.append([label, state, f"{f['batches']}/30（成交 {f['trades']}/20）", _number(f['net']), _number(gap, ' 点')])
        except (KeyError, ValueError, TypeError, OSError, AttributeError):
            rows.append([label, '暂停，版本账或结算记录待核', '—', '—', '—'])
    forward = _table('同版模型前向验证', ['模型', '判断', '不重叠批次 / 门槛', '净均', '较基准'], rows,
                           '仅计登记后当天收盘锁定且截至当日已结算的批次。五日模型与五日涨幅榜配对。'
                           '三日模型对照原四项与同日全样本，取较强基准，并按登记规则检查双倍成本和回撤。')
    extra = []
    try:
        audit = _json(paths.DATA / 'research' / 'lens-identity' / f'{day}.json')
        if (audit['version'], audit['day'], audit['model'], audit['rows'], audit['before']) != (
                lens_identity.VERSION, day, version, n, known):
            raise ValueError('核验摘要与研究样本不一致')
        extra = audit['tables']
        if not isinstance(extra, list) or not all(isinstance(t, dict) and {'title', 'columns', 'rows', 'note'} <= t.keys() for t in extra):
            raise ValueError('核验摘要不完整')
    except (OSError, ValueError, KeyError, TypeError):
        coverage['note'] += ' 缺同日、同版且样本数匹配的独立补核摘要。'
        extra = []
    return coverage, historical, forward, extra


def build(data, desk) -> dict:
    day = _day(desk['day'])
    tables, notes = [], []
    reviewed = []
    try:
        tables.append(_methods(desk.get('study', {}), day))
    except (ValueError, TypeError, KeyError, AttributeError):
        notes.append('逐年方法验证暂停，缺截止日前同版本的完整研究摘要。')
    try:
        rules = _frozen(day)
        tables.append(rules)
        reviewed.extend(row[0] for row in rules['rows'] if row[-1] == '通过')
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ZeroDivisionError):
        notes.append('冻结验证暂停，登记、指纹或该截止日的完整账本待核。')
    try:
        coverage, history, forward, audits = _models(day)
        tables.extend((coverage, history, forward, *audits))
        reviewed.extend(row[0] for row in forward['rows'] if row[1] == '可提交人工复核')
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        notes.append('模型验证暂停，同日研究报告、样本覆盖或源码版本待核。')
    dates = [d for d in data.get('dates', []) if d <= day]
    market = data.get('market', {})
    snapshots = sum(bool(market.get(d, {}).get('rows')) for d in dates)
    title = '可提交人工复核：' + '、'.join(reviewed) if reviewed else '尚无可确认通过的策略或模型'
    return dict(title=title if tables else '研究证据暂缺',
                summary=f'截至 {day}。逐年回测属于历史重算。冻结规则和模型按各自预登记门槛评估。',
                metrics=[['研究截止', day], ['近期可核行情快照', f'{snapshots}/{len(dates)} 个市场日']],
                tables=tables, notes=notes + ['模型换版后重新积累前向批次。历史试验之间可能相关，不能将最佳结果当成独立验证。'])
