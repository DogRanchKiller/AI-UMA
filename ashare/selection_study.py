"""三组选股离线研究。只接受本次资料包的答复，历史重算只供复盘。"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from datetime import date, datetime
import json
from pathlib import Path
from statistics import fmean

import numpy as np
import pandas as pd

from . import bars, board, daily_picks, exchange_calendar, paper, paths, patterns, scorecard, sources, track

GROUPS = ('rule', 'ai', 'joint')
PRIMARY = 'd2'
PERIODS = (PRIMARY, 'd3', 'd5', 'd10', 'd20', 'rule')
CONTROLS = [(g, ref) for g in GROUPS for ref in ('market', 'rule') if g != ref]
VERSION = 'selection-3'
PRESET = dict(version='decision-d2-1', anchor='2026-12-28', stride=2, block_size=20, primary=PRIMARY,
              seats=2, cash=0., blocked=0., cost=patterns.COST, market_min=.99, cutoff='09:15:00+08:00',
              calendar='沪深交易所确认交易日', entry='次日开盘', exit='第二日收盘，跌停顺延至可卖开盘',
              missing='三组缺有效单、缺行情或区块未满不判优，主板未结算不对照',
              overlap='实际退出日不得触及下个计划买入日', interval='双侧95%配对t区间')
SCOPE = '仅限已覆盖样本，缺失可能带来偏差。仅供离线研究，不能替代正式资格。'
MARK_NOTICE = 'D+2 收盘账面估值，不可作为实际退出或晋级依据。'
MARK_PRESET = dict(PRESET, version='decision-mark-d2-1', exit='D+2当日复权收盘估值，卖出受限也按当日收盘',
                   overlap='只计至D+2收盘，不使用后续成交', restricted='收盘跌停或一字跌停，占可估值持仓比例',
                   scope=MARK_NOTICE)
TASK = ('只用本包公开资料，按次日开盘、第二天收盘退出的净收益目标，从全池按优先级选最多两只或主动空仓。'
        '开盘涨停买不进，跌停顺延，往返成本 0.3%。缺数为 null。返回 decision（pick 或 cash）、'
        'codes（有序代码数组，空仓为 []）、reason（选择或放弃的依据和反证）。')


def _target(day):
    signal = date.fromisoformat(day)
    if str(signal) != day or exchange_calendar.is_session(signal) is not True:
        raise ValueError(f'{day} 不是已核实的交易日')
    target = exchange_calendar.next_session(signal)
    if not target:
        raise ValueError(f'{day} 下一交易日待核')
    return str(target)


def _sealed(**body):
    return dict(body, sha256=daily_picks._seal(body))


def _read(path):
    record = paper._read(path)
    digest = record.pop('sha256', None)
    if digest != daily_picks._seal(record):
        raise ValueError(f'{path.name} 摘要缺失或不符')
    return dict(record, sha256=digest)


def _time(stamp):
    value = datetime.fromisoformat(stamp)
    if value.tzinfo is None:
        raise ValueError('时间必须带时区')
    return value.astimezone(scorecard.BJ)


def _prepare(day):
    pool = daily_picks.packet(day)
    # 四榜原始顺序可能带有偏好。只保留公开标量，避免把嵌套的扩展资料带进包。
    pool['candidates'].sort(key=lambda row: row[0])
    pool['market'] = {k: v for k, v in pool['market'].items() if k != 'hot' and not isinstance(v, (list, dict))}
    snapshot = sources.saved_table(paths.day_dir(day)/'market.csv', require_date=True)
    names = snapshot.set_index('code').name.fillna('')
    allowed = names.map(board.tradable_name)
    if any(not allowed.get(row[0], False) for row in pool['candidates']):
        raise ValueError('候选股缺当日名称或当日不适用，不能建包')
    special = set(names.index[~allowed])
    ranked = deepcopy(pool)
    rule = daily_picks.choose(ranked, special)
    ranking = dict(rule=rule, chosen=ranked['chosen'], scores={r[0]: r[-1] for r in ranked['candidates']})
    return pool, ranking


def _packets(pool, ranking, at, version=VERSION):
    rule = ranking['rule']
    codes = [r[0] for r in pool['candidates']]
    if (rule['top'] != 2 or rule['exit'] != PRIMARY or len(set(codes)) != len(codes)
            or set(codes) != ranking['scores'].keys()):
        raise ValueError('规则只数、主周期或候选池不符')
    ranked = sorted((c for c in codes if ranking['scores'][c] is not None
                     and ranking['scores'][c] > rule['threshold'] * 100), key=lambda c: (-ranking['scores'][c], c))
    if ranking['chosen'] != ranked[:rule['top']]:
        raise ValueError('规则名单与封存分数不符')
    base = dict(version=version, day=pool['date'], target=_target(pool['date']), at=at,
                pool=pool, pool_sha256=daily_picks._seal(pool))
    if version in ('selection-2', VERSION):
        base['preset'] = PRESET
    elif version != 'selection-1':
        raise ValueError('未知封包版本')
    if version == VERSION:
        base['mark_preset'] = MARK_PRESET
        base['identity'] = '信号日主板名称快照，身份未知计入缺数，不用当前名册补齐'
    return {
        'rule': _sealed(**base, group='rule', ranking=ranking),
        'ai': _sealed(**base, group='ai', instruction=TASK),
        'joint': _sealed(**base, group='joint', ranking=ranking,
                         instruction=TASK+'可保留、否决或重排规则提名，也可从同池替换或全部放弃，说明取舍。'),
    }


def pack(root, day):
    _target(day)
    if not daily_picks._prospective(day, paper._now()):
        raise ValueError('仅当日 15:00 至 21:38 前可建包，历史请用 replay')
    pool, ranking = _prepare(day)
    now = paper._now()
    if not daily_picks._prospective(day, now) or day <= ranking['rule']['trained'][-1]:
        raise ValueError('已过建包时间或信号日仍在训练期')
    packets = _packets(pool, ranking, now.isoformat())
    folder = root/day
    folder.mkdir(parents=True, exist_ok=False)
    for group, packet in packets.items():
        paper._write(folder/group/'packet.json', packet, exclusive=True)
    codes = ranking['chosen']
    receipt = _sealed(packet_sha256=packets['rule']['sha256'], received_at=now.isoformat(),
                      decision='pick' if codes else 'cash', codes=codes)
    paper._write(folder/'rule'/'receipt.json', receipt, exclusive=True)
    return dict(day=day, target=packets['ai']['target'], count=len(pool['candidates']),
                pool_sha256=packets['ai']['pool_sha256'], groups=list(packets))


def _packet(folder, group):
    original = _read(folder/'rule'/'packet.json')
    pool, ranking = original['pool'], original['ranking']
    if (pool['date'] != folder.name or not daily_picks._prospective(folder.name, _time(original['at']))
            or folder.name <= ranking['rule']['trained'][-1]):
        raise ValueError('原包日期或事前时点不符')
    expected = _packets(pool, ranking, original['at'], original['version'])
    packet = original if group == 'rule' else _read(folder/group/'packet.json')
    if original != expected['rule'] or packet != expected[group]:
        raise ValueError('原包版本、候选池或分组不符')
    return packet


def _check_answer(answer, packet, received):
    fields = {'day', 'group', 'packet_sha256', 'at', 'model', 'decision', 'codes', 'reason', 'sha256'}
    if set(answer) != fields or (answer['day'], answer['group'], answer['packet_sha256']) != (
            packet['day'], packet['group'], packet['sha256']):
        raise ValueError('答复字段、日期、分组或资料包摘要不符')
    if answer['sha256'] != daily_picks._seal({k: v for k, v in answer.items() if k != 'sha256'}):
        raise ValueError('答复摘要不符')
    if not _time(packet['at']) <= _time(answer['at']) <= received:
        raise ValueError('答复早于建包或晚于接收')
    if not all(isinstance(answer[k], str) and answer[k].strip() for k in ('model', 'reason')):
        raise ValueError('缺模型版本或决策依据')
    codes = answer['codes']
    pool = {row[0] for row in packet['pool']['candidates']}
    if (not isinstance(codes, list) or len(codes) > 2 or not all(isinstance(c, str) and c in pool for c in codes)
            or len(set(codes)) != len(codes) or answer['decision'] != ('pick' if codes else 'cash')):
        raise ValueError('须明确选择同池不重复的 1 至 2 只，或明确空仓')


def receive(root, day, group, path):
    _target(day)
    if group not in ('ai', 'joint'):
        raise ValueError('只接收 ai 或 joint 外部答复')
    packet = _packet(root/day, group)
    answer = paper._read(path)
    now = paper._now()
    _check_answer(answer, packet, now)
    receipt = _sealed(packet_sha256=packet['sha256'], received_at=now.isoformat(), answer=answer)
    paper._write(root/day/group/'receipt.json', receipt, exclusive=True)
    return _record(root/day, group)


def _record(folder, group):
    path = folder/group/'receipt.json'
    empty = dict(eligible=False, codes=None, evidence='none')
    if not path.is_file():
        return dict(empty, status='缺单', reason='未收到回执' if (path.parent/'packet.json').is_file() else '未建包')
    try:
        packet, receipt = _packet(folder, group), _read(path)
        at = _time(receipt['received_at'])
        if receipt['packet_sha256'] != packet['sha256'] or at > paper._now():
            raise ValueError('回执与原包不符或接收时间尚未到达')
        if group == 'rule':
            codes = packet['ranking']['chosen']
            if (receipt['codes'] != codes or receipt['decision'] != ('pick' if codes else 'cash')
                    or receipt['received_at'] != packet['at']):
                raise ValueError('规则回执与原包不符')
            version = packet['ranking']['rule']['version']
        else:
            answer = receipt['answer']
            _check_answer(answer, packet, at)
            codes, version = answer['codes'], answer['model']
        seal = scorecard._seal(group, path, folder.name, version, receipt['received_at'], target=packet['target'])
        status = ('有单' if codes else '主动空仓') if seal['eligible'] else '仅复盘'
        return dict(status=status, codes=codes, eligible=seal['eligible'], evidence=seal['evidence'],
                    cutoff=packet['target']+'T'+PRESET['cutoff'], count=len(codes),
                    packet_version=packet['version'],
                    reason=seal['proof'], version=version, received_at=receipt['received_at'],
                    answered_at=packet['at'] if group == 'rule' else answer['at'],
                    pool_sha256=packet['pool_sha256'], receipt_sha256=receipt['sha256'])
    except scorecard.BAD_INPUT as exc:
        return dict(empty, status='原件无效', reason=str(exc))


def _windows(frame, first):
    """每行往后到哪一行仍是同股连续有效交易日，含跌停顺延段。"""
    last = frame.date.max()
    days = list(map(str, exchange_calendar.confirmed_sessions(date.fromisoformat(first), date.fromisoformat(last))))
    following = dict(zip(days, days[1:]))
    prices = frame[['open', 'high', 'low', 'close', 'preclose', 'volume', 'adj']].to_numpy(float)
    valid = (np.isfinite(prices) & (prices > 0)).all(axis=1)
    linked = (frame.code.eq(frame.code.shift(-1)) & frame.date.map(following).eq(frame.date.shift(-1))).to_numpy(copy=True)
    linked[:-1] &= valid[1:]
    linked[-1] = False
    end = np.minimum.accumulate(np.where(linked, len(frame), frame.index)[::-1])[::-1]
    frame['through'] = end
    frame['truncated'] = frame.date.to_numpy()[end] != last


def _outcome(row, frame, period, target):
    if row is None:
        return '缺信号日行情', None, None
    if pd.isna(row.buy):
        return '未结算', None, None
    i = row.row
    through = frame.at[i, 'through']
    if through == i or pd.isna(row.gap) or frame.at[i+1, 'date'] != target:
        return '停牌或缺目标日行情', None, None
    if not row.buy:
        return '买不进', 0., target
    unavailable = ('停牌或持有期缺档' if frame.at[i, 'truncated'] else '未结算', None, None)
    if period == 'mark':
        if i + 2 > through:
            return unavailable
        restricted = frame.at[i+2, 'dt'] or frame.at[i+2, 'locked']
        value = frame.at[i+2, 'c'] / frame.at[i+1, 'o'] - 1 - patterns.COST
        return '受限估值' if restricted else '已估值', float(value), frame.at[i+2, 'date']
    if period == 'rule':
        if pd.isna(row.hold) or i + 1 + int(row.hold) > through:
            return unavailable
        result = scorecard._outcome(row, frame)
        return result['status'], result['net'], result['exit_day']
    sell = i + int(period[1:])
    if sell > through:
        return unavailable
    wait = frame.at[sell, 'close_wait']
    if pd.isna(wait) or sell + int(wait) > through:
        return unavailable
    # close_fill 已包含跌停顺延开盘价，和 o 使用同一复权因子基准。
    value = frame.at[sell, 'close_fill'] / frame.at[i+1, 'o'] - 1 - patterns.COST
    return '成交', float(value), frame.at[sell + int(wait), 'date']


def _batch(codes, lookup, frame, period, target, *, market=False, unknown=0):
    if codes is None or (market and not codes and not unknown):
        return None
    if not market and not codes and period != 'mark':
        return dict(status='主动空仓', mean=0., exit_day=target, counts={}, partial=False)
    rows = [_outcome(lookup.get(code), frame, period, target) for code in codes]
    counts = Counter(status for status, _, _ in rows)
    if unknown:
        counts['缺信号日身份'] = unknown
    values = [value for _, value, _ in rows if value is not None]
    partial = len(values) != len(rows) + unknown
    status = '未结算' if counts['未结算'] else '缺数' if partial else '已结算'
    if period == 'mark':
        marked = counts['已估值'] + counts['受限估值']
        restricted = dict(count=counts['受限估值'], marked=marked,
                          ratio=counts['受限估值']/marked if marked else None)
        if not market:
            restricted['codes'] = [c for c, (s, _, _) in zip(codes, rows) if s == '受限估值']
        return dict(status=status if partial else '账面估值' if codes else '主动空仓',
                    counts=dict(counts), partial=partial, restricted=restricted,
                    observed_mean=fmean(values) if values else None,
                    mean=None if partial else fmean(values) if values else 0.)
    batch = dict(status=status, counts=dict(counts), partial=partial,
                 mean=fmean(values) if not partial else None,
                 exit_day=max((end for _, _, end in rows if end), default=None))
    if market and partial:
        batch['observed_mean'] = fmean(values) if counts['成交'] else None
    if not market:
        batch['seats'] = [dict(code=c, status=s, net=v, exit_day=e) for c, (s, v, e) in zip(codes, rows)]
    return batch


def _pair(group, ref, night, batches):
    records, target = night['groups'], night['target']
    left, right = batches[group], batches[ref]
    source = records[group]
    pair = dict(group=group, ref=ref, target_day=target, complete=False, diff=None, end=None)
    if not source['eligible'] or (ref == 'rule' and not records[ref]['eligible']):
        return dict(pair, status='缺有效事前单')
    if not source['codes'] or (ref == 'rule' and len(source['codes']) != len(records[ref]['codes'])):
        return dict(pair, status='空仓或入选只数不同')
    if ref == 'rule' and any(source[k] != records[ref][k] for k in ('pool_sha256', 'cutoff')):
        return dict(pair, status='候选池或截止时间不一致')
    if right is None or left['partial'] or right['partial']:
        return dict(pair, status='未结算' if any(b and b['status'] == '未结算' for b in (left, right)) else '缺数')
    # 等概率抽取同样只数的等权篮子，其期望就是全集等权均值。
    if ref == 'market' and sum(right['counts'].values()) < len(source['codes']):
        return dict(pair, status='主板可抽取只数不足')
    return dict(pair, status='已配对', complete=True, diff=left['mean']-right['mean'],
                count=len(source['codes']), end=max(left['exit_day'], right['exit_day']))


def _covered_market(batch, *, mark=False):
    """可核实部分另列，绝不回填严格对照。"""
    counts = batch['counts'] if batch else {}
    total = sum(counts.values())
    valid = ('已估值', '受限估值', '买不进') if mark else ('成交', '买不进')
    known = sum(counts.get(k, 0) for k in valid)
    coverage = known / total if total else None
    missing = {k: n for k, n in counts.items() if k not in valid}
    reasons = []
    if not total:
        reasons.append('无可核主板全集')
    elif coverage < PRESET['market_min']:
        reasons.append('主板覆盖不足99%')
    if counts.get('未结算'):
        reasons.append('主板仍有未结算')
    observed = batch.get('observed_mean', batch['mean']) if batch else None
    if known and known == counts.get('买不进'):
        observed = 0.
    result = dict(total=total, known=known, coverage=coverage, counts=counts, missing=missing,
                  observed_mean=observed, mean=None if reasons else observed, reasons=reasons)
    if mark:
        result['restricted'] = batch['restricted'] if batch else None
    else:
        result['exit_day'] = batch['exit_day'] if batch else None
    return result


def _market_rows(frame, days):
    candidates = frame.loc[frame.date.isin(days) & frame.n.ge(patterns.MIN_BARS) & frame.volume.gt(0),
                           ['date', 'code']]
    market, missing = {}, {}
    for day, group in candidates[candidates.code.map(board.is_main)].groupby('date'):
        snapshot = sources.saved_table(paths.DAILY/day/'market.csv', require_date=True)
        if snapshot is None or 'name' not in snapshot:
            missing[day] = len(group)
            continue
        names = group.code.map(snapshot.set_index('code').name).fillna('').map(board.clean_name)
        missing[day] = int(names.eq('').sum())
        indices = group.index[names.map(board.tradable_name)]
        market[day] = {frame.at[r.row, 'code']: r for r in patterns.outcomes(frame, indices).itertuples()}
    return market, missing


def _discovery(day, night, lookup, frame):
    """单列百万研究原单中池外的新买入提名，不参与同池三组判优。"""
    target = night['target']
    path = paths.DATA/'ai_million'/'research'/f'{target}.json'
    if not path.is_file():
        return dict(status='缺开放研究单')
    try:
        data = paper._read(path)
        packet = data['packet']
        call = data['attempts'][-1]['call']
        if (data['day'] != day or packet['day'] != day or packet['target'] != target or data['target'] != target
                or data['status'] not in ('已有预案', '主动空仓') or not call.get('response_id')
                or call['model'] != data['model'] or call['returned'] != data['model']
                or not _time(day+'T15:00+08:00') <= _time(data['at']) <= _time(call['started_at'])
                <= _time(data['reviewed_at']) <= _time(data['finished_at']) <= paper._now()
                or _time(data['finished_at']) >= _time(target+'T'+PRESET['cutoff'])):
            return dict(status='开放研究时点或回执待核')
        if data['status'] == '主动空仓':
            return dict(status='主动空仓')
        accepted = {r['code'] for r in data['ranking']['choices'] if r['entry'] and r['supporting_sources']}
        buys = [r['code'] for r in data['reports'] if r['plan']['action'] == '买入'
                and r['code'] in accepted and r['code'] not in packet['positions']]
        if len(set(buys)) != len(buys) or not set(buys) <= packet['stocks'].keys():
            return dict(status='开放提名与研究包不符')
    except scorecard.BAD_INPUT:
        return dict(status='开放研究原件待核')
    outside = sorted(set(buys) - night['pool_codes'])
    if not outside:
        return dict(status='无池外新提名')
    # 直接使用当日可核的主板全集，不能把后补行情或当前股票名册拿来填缺口。
    batch = _batch(outside, lookup, frame, PRIMARY, target)
    result = dict(status=batch['status'], batch=batch, model=data['model'], received_at=data['finished_at'],
                  diffs={}, scope='池外提名等权，按三组相同买卖与费用复算，仅描述选股，不计模拟成交或资格')
    if not batch['partial']:
        for group, ref in night['periods'][PRIMARY]['batches'].items():
            if ref and not ref['partial'] and ref['counts']:
                result['diffs'][group] = batch['mean'] - ref['mean']
    return result


def _results(nights):
    issues = []
    market, missing = {}, {}
    frame = None
    try:
        history = bars.load()
        if history.empty:
            raise ValueError('日线缺失')
        features = patterns.features(history)
        _windows(features, min(nights))
        frame = features
        legacy = {d for d, n in nights.items() if n['groups']['rule'].get('packet_version') in ('selection-1', 'selection-2')}
        market, missing = _market_rows(frame, nights.keys() - legacy)
        if legacy:
            info = pd.read_csv(paths.DATA/'info.csv', dtype={'code': str})
            baseline = track._baseline(frame, sorted(legacy), info)
            if not baseline.empty:
                for day, group in baseline.groupby('date'):
                    market[day] = {frame.at[r.row, 'code']: r for r in group.itertuples()}
    except scorecard.BAD_INPUT as exc:
        issues.append(f'行情或主板随机缺数：{exc}')
    for day, night in nights.items():
        target, records = night['target'], night['groups']
        lookup = market.get(day, {})
        universe = list(lookup)
        unknown = missing.get(day, 0)
        if not lookup:
            issues.append(f'{day} 缺同日主板随机')
        choices = {g: r['codes'] if r['eligible'] or r['status'] == '规则复算' else None
                   for g, r in records.items()}
        codes = {code for selected in choices.values() if selected for code in selected}
        extra = codes - lookup.keys()
        if extra and frame is not None:
            indices = frame.index[frame.date.eq(day) & frame.code.isin(extra)]
            lookup = lookup | {frame.at[r.row, 'code']: r for r in patterns.outcomes(frame, indices).itertuples()}
        night['periods'] = {}
        for period in PERIODS:
            batches = {g: _batch(selected, lookup, frame, period, target) for g, selected in choices.items()}
            if records['rule']['status'] == '规则复算' and not choices['rule']:
                batches['rule']['status'] = '复算无入选'
            batches['market'] = _batch(universe, lookup, frame, period, target, market=True, unknown=unknown)
            if batches['market'] and batches['market']['partial']:
                issues.append(f'{day} {period} 主板随机有缺数或未结算，未计入完整配对')
            pairs = [_pair(group, ref, night, batches) for group, ref in CONTROLS]
            night['periods'][period] = dict(batches=batches, pairs=pairs)
        night['covered_market'] = _covered_market(night['periods'][PRIMARY]['batches']['market'])
        if 'pool_codes' in night:
            night['discovery'] = _discovery(day, night, market.get(day, {}), frame)
            del night['pool_codes']
        marked = {g: _batch(selected, lookup, frame, 'mark', target)
                  if records[g].get('packet_version') == VERSION else None for g, selected in choices.items()}
        base = _batch(universe, lookup, frame, 'mark', target, market=True, unknown=unknown)
        night['mark'] = dict(notice=MARK_NOTICE, day=_target(target), batches=marked,
                             market=_covered_market(base, mark=True))
    return issues


def _verdict(rows, period):
    complete = [r for r in rows if r['complete']]
    n = len(complete)
    overlap = any(a['end'] >= b['target_day'] for a, b in zip(complete, complete[1:]))
    reasons = []
    if overlap:
        reasons.append('批次重叠，不判优')
    if n != len(rows):
        reasons.append(f'配对不完整（{n}/{len(rows)}），不判优')
    if period != PRIMARY:
        reasons.append('辅助周期仅作描述')
    if not reasons:
        return scorecard._verdict(complete)
    mean = fmean(r['diff'] for r in complete) if n else None
    warning = '，'.join(reasons)
    return dict(n=n, mean=mean, interval=None, conclusion='不能判断，'+warning, warning=warning, batches=n, raw=mean)


def _decision_day(day, night, next_entry, *, mark=False):
    records = night['groups']
    batches = night['mark']['batches'] if mark else night['periods'][PRIMARY]['batches']
    reasons, means, cash_slots = [], {}, {}
    for group, record in records.items():
        batch = batches[group]
        means[group] = cash_slots[group] = None
        if not record['eligible']:
            reasons.append(f"{group} {record['status']}")
        elif mark and record['packet_version'] != VERSION:
            reasons.append(f'{group} 未事前绑定账面估值口径')
        elif record['packet_version'] == 'selection-1':
            reasons.append(f'{group} 未事前绑定新版口径')
        elif batch['partial']:
            reasons.append(f"{group} 选股行情{batch['status']}")
        else:
            count = record['count']
            cash_slots[group] = PRESET['seats'] - count
            means[group] = batch['mean'] * count / PRESET['seats']
            if not mark and batch['exit_day'] >= next_entry:
                reasons.append(f'{group} 顺延退出与下次买入重叠')
    if len({(r['pool_sha256'], r['cutoff']) for r in records.values() if r['eligible']}) > 1:
        reasons.append('三组候选池或截止时间不一致')
    market = night['mark']['market'] if mark else night['covered_market']
    market_reasons = list(market['reasons'])
    if not mark and market['exit_day'] and market['exit_day'] >= next_entry:
        market_reasons.append('主板顺延退出与下次买入重叠')
    means['market'] = market['mean']
    row = dict(day=day, target=night['target'], means=means, cash_slots=cash_slots,
               reasons=reasons, market_reasons=market_reasons)
    if mark:
        row.update(notice=MARK_NOTICE, mark_day=night['mark']['day'],
                   restricted={g: b['restricted'] if b else None for g, b in (batches | {'market': market}).items()})
    else:
        row['next_entry'] = next_entry
    return row


def _blocks(nights, sessions, *, mark=False):
    planned = sessions[::PRESET['stride']]
    size = PRESET['block_size']
    blocks = []
    for start in range(0, len(planned), size):
        rows = []
        for day in planned[start:start+size]:
            next_entry = None if mark else _target(nights[day]['mark']['day'])
            rows.append(_decision_day(day, nights[day], next_entry, mark=mark))
        reasons = [f"{r['day']} {x}" for r in rows for x in r['reasons']]
        if len(rows) < size:
            reasons.append(f'区块未满（{len(rows)}/{size}）')
        market_reasons = [f"{r['day']} {x}" for r in rows for x in r['market_reasons']]
        comparisons = []
        for group, ref in CONTROLS:
            blocked = reasons or (ref == 'market' and market_reasons)
            if blocked:
                result = dict(n=0, mean=None, interval=None, conclusion='整块不判优')
            else:
                pairs = [dict(complete=True, target_day=r['target'], diff=r['means'][group]-r['means'][ref],
                              end=r['mark_day'] if mark else max(
                                  nights[r['day']]['periods'][PRIMARY]['batches'][k]['exit_day']
                                  for k in (group, ref))) for r in rows]
                result = _verdict(pairs, PRIMARY)
            result['conclusion'] += '。'+SCOPE
            if mark:
                result['conclusion'] = MARK_NOTICE + result['conclusion']
            comparisons.append(dict(group=group, ref=ref, **result))
        blocks.append(dict(number=len(blocks)+1, rows=rows, reasons=reasons, market_reasons=market_reasons,
                           comparisons=comparisons))
        if mark:
            blocks[-1]['notice'] = MARK_NOTICE
    return blocks


def report(root, days=(), *, through=None):
    requested = set(days)
    if not requested and not through:
        raise ValueError('请指定报告末日')
    through = through or max(requested)
    end = date.fromisoformat(through)
    if str(end) != through or end.year not in exchange_calendar.HOLIDAYS or any(d > through for d in requested):
        raise ValueError('末日超出已核实日历或早于指定日期')
    sessions = [str(d) for d in exchange_calendar.confirmed_sessions(date.fromisoformat(PRESET['anchor']), end)]
    nights = {day: dict(target=_target(day), groups={g: _record(root/day, g) for g in GROUPS})
              for day in sorted(requested.union(sessions))}
    for day, night in nights.items():
        rule = night['groups']['rule']
        if rule['eligible'] and rule['packet_version'] == VERSION:
            night['pool_codes'] = {r[0] for r in _packet(root/day, 'rule')['pool']['candidates']}
    issues = _results(nights) if nights else []
    comparisons = {}
    for period in PERIODS:
        rows = [r for night in nights.values() for r in night['periods'][period]['pairs']]
        comparisons[period] = [dict(group=g, ref=ref, **_verdict(
            [r for r in rows if r['group'] == g and r['ref'] == ref], period)) for g, ref in CONTROLS]
    decision = dict(preset=PRESET, through=through, scope=SCOPE, blocks=_blocks(nights, sessions),
                    mark_preset=MARK_PRESET, mark_blocks=_blocks(nights, sessions, mark=True))
    return dict(mode='事前研究', primary=PRIMARY, nights=nights, comparisons=comparisons, decision=decision, issues=issues)


def replay(day):
    target = _target(day)
    pool, ranking = _prepare(day)
    groups = {g: dict(status='缺单', eligible=False, codes=None) for g in GROUPS}
    groups['rule'] = dict(status='规则复算', eligible=False, codes=ranking['chosen'])
    night = dict(target=target, groups=groups, count=len(pool['candidates']), pool_sha256=daily_picks._seal(pool),
                 rule=ranking['rule'], in_training=day <= ranking['rule']['trained'][-1])
    issues = _results({day: night})
    return dict(mode='仅复盘', day=day, **night, issues=issues)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('pack', 'import', 'report', 'replay'):
        command = commands.add_parser(name)
        if name != 'replay':
            command.add_argument('--root', type=Path, required=True, help='独立研究目录')
        if name == 'report':
            command.add_argument('days', nargs='*', help='严格对照日期，默认以最后一天为末日')
            command.add_argument('--through', help='自动补齐锚点到末日的全部交易日')
        else:
            command.add_argument('day')
        if name == 'import':
            command.add_argument('group', choices=('ai', 'joint'))
            command.add_argument('path', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'pack':
            result = pack(args.root, args.day)
        elif args.command == 'import':
            result = receive(args.root, args.day, args.group, args.path)
        elif args.command == 'report':
            result = report(args.root, args.days, through=args.through)
        else:
            result = replay(args.day)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except scorecard.BAD_INPUT as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
