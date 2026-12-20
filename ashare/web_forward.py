"""只读 R21 封存链。网页只取五组模拟统计和候选观察，不加载研究引擎。"""
from datetime import date, datetime, time
import json

from . import board, exchange_calendar
from .forward_brief import BJ, _digest


START = '2026-12-18'
MODES = ('灵活单仓', '修复站稳', '留空站稳', '密集择强', '低吸确认')
LABELS = {'E1': '趋势', 'C2': '回调低吸', 'N': '普跌修复'}
DECLINED = ('回撤暂停', '持仓占用', '在途占用', '预留后不足一手', '余量不足', '不足一手', '成交难度', '往返费高')


def _sealed(root, today):
    previous = _digest(json.loads((root / 'lock.json').read_bytes()))
    files = sorted((root / 'forward').glob('*.json'))
    if not files or files[0].stem != START:
        raise ValueError('缺首日封存')
    for file in files:
        row = json.loads(file.read_bytes())
        digest = row.pop('digest')
        if file.stem != row['day'] or row['previous'] != previous or digest != _digest(row):
            raise ValueError('封存链不符')
        previous = digest
        day = date.fromisoformat(row['day'])
        at = datetime.fromisoformat(row['at'])
        following = exchange_calendar.next_session(day)
        timely = bool(following and at < datetime.combine(following, time(9, 15), BJ))
        if (str(day) != row['day'] or not exchange_calendar.is_session(day)
                or row['next_day'] != (str(following) if following else None)
                or row['timely'] is not timely or not datetime.combine(day, time(15), BJ) <= at <= datetime.now(BJ)):
            raise ValueError('封存时间不符')
        if day <= today:
            yield row


def _group(name, state, day):
    ledger = state['ledger']
    pause = state.get('pause', '')
    if (ledger['day'] != day or ledger['held'] not in (0, 1) or ledger['waiting'] not in (0, 1)
            or ledger['held'] + ledger['waiting'] > 1
            or type(state['n']) is not int or state['n'] < 0
            or type(state['drawdown']) not in (float, int) or not 0 <= state['drawdown'] <= 100
            or type(pause) is not str or (pause and date.fromisoformat(pause) > date.fromisoformat(day))):
        raise ValueError('模拟汇总待核')
    status = '持仓' if ledger['held'] else '在途' if ledger['waiting'] else '空仓'
    reasons = {d['reason'] for d in state['decisions'] if d['signal'] == day and d['action'] == '放弃'}
    if not reasons.issubset(DECLINED):
        raise ValueError('模拟原因待核')
    return dict(name=name, status=status, pause=pause, closed=state['n'], drawdown=state['drawdown'],
                declined='、'.join(sorted(reasons)))


def _candidate(c, breadth, first_repair):
    code, key, keep = c['code'], c['key'], c['keep']
    accepted = c['accepted']
    if (not board.is_main(code) or type(keep) is not bool or type(c['peer_missing']) is not bool
            or not isinstance(accepted, list) or not set(accepted).issubset(MODES)):
        raise ValueError('候选待核')
    # 不采用原始 reason 或其它自由文本。缺同业只影响部分筛选，不能解释趋势门槛。
    if key == 'E1':
        reason = f"近五日平均上涨占比 {breadth:.2%}，{'符合' if keep else '不符合'} 45% 至不足 55% 的要求"
    elif key == 'C2':
        reason = '成交量' + ('达到' if keep else '低于') + '此前五日均量'
        if '密集择强' in accepted and '低吸确认' not in accepted:
            reason += '，弱市下未通过二次强势确认'
    else:
        reason = ('修复首位' if accepted else '修复首位未站稳') if first_repair else '非修复首位，不递补'
    return dict(code=code[2:], kind=LABELS[key], reason=reason, groups=accepted,
                missing=c['peer_missing'], follow=[])


def read(data, today):
    root = data / 'research' / 'evo-r21'
    if not (root / 'forward').is_dir():
        return {}
    days, index = {}, {}
    try:
        for row in _sealed(root, today):
            day = row['day']
            groups = [_group(name, row['accounts'][name], day) for name in MODES]
            if (type(row['observed']) is not int or row['observed'] < 0
                    or type(row['breadth5']) not in (float, int) or not 0 <= row['breadth5'] <= 1):
                raise ValueError('样本待核')
            candidates = []
            if row['timely']:
                first_repair = True
                for c in row['candidates']:
                    item = _candidate(c, row['breadth5'], first_repair)
                    if c['key'] == 'N':
                        first_repair = False
                    candidates.append(item)
                    index[day, c['code'], c['key']] = item
            # 后续封存才有观察结果，同时放回原候选，按日期切换可查。
            tracked = []
            for t in row['tracked']:
                item = index[t['signal'], t['code'], t['key']]
                horizon, status, change = t['horizon'], t['status'], t['change']
                if (type(horizon) is not int or horizon not in (1, 2, 3) or not t['signal'] < t['day'] <= day
                        or status not in ('可核', '停牌', '缺价') or str(date.fromisoformat(t['day'])) != t['day']
                        or (type(change) not in (int, float) if status == '可核' else change is not None)):
                    raise ValueError('观察结果待核')
                point = dict(day=t['day'], horizon=horizon, change=change, status=status)
                item['follow'].append(point)
                tracked.append(dict(**point, signal=t['signal'], code=item['code'], kind=item['kind']))
            days[day] = dict(groups=groups, candidates=candidates, tracked=tracked, timely=row['timely'],
                             observed=row['observed'], at=datetime.fromisoformat(row['at']).astimezone(BJ).strftime('%m/%d %H:%M'))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None
    return days
