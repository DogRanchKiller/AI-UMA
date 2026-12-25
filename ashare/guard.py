"""值守当前分钟，核对已经结束的档位。只重启原采集任务，不补历史报价。"""
import argparse
import json
import os
import subprocess
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from . import exchange_calendar, minute, paths, radar, run_status


def _restart(hm):
    if os.name == 'nt' and paths.HOME == paths.ROOT:
        cmd = ("$t=Get-ScheduledTask -TaskPath '\\' -TaskName 'AI股市分析-分钟采样' -ErrorAction Stop\n"
               f"if ($t.State -eq 'Ready' -and (Get-Date -Format 'HH:mm') -eq '{hm}' -and (Get-Date).Second -le 50) "
               "{Start-ScheduledTask -InputObject $t -ErrorAction Stop; 'started'} else {$t.State}")
        return subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',cmd],
                              capture_output=True,check=True,timeout=8).stdout.decode('ascii','replace').strip()
    if os.name != 'nt' and paths.HOME != paths.ROOT:
        import fcntl
        with (paths.HOME/'capture.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 'running'
            if minute._now().strftime('%H:%M') == hm:
                return minute.capture()
    return '未启用补采'


def retry(now):
    folder = paths.DATA/'minute'/str(now.date())
    stamp = now.strftime('%H%M')
    target = folder/'slots'/f'{stamp}.json'
    if target.exists():
        return ''
    # 两个值守可能先后看到 Ready；IgnoreNew 只阻止同时运行，不能阻止失败后的再次启动。
    claim = folder/'guard-retry'/stamp
    claim.parent.mkdir(parents=True,exist_ok=True)
    try:
        claim.touch(exist_ok=False)
    except FileExistsError:
        return '已检查补采'
    return '' if target.exists() else _restart(now.strftime('%H:%M'))


def _codes(value):
    return (isinstance(value, list) and all(isinstance(code, str) and code for code in value)
            and len(value) == len(set(value)))


def _plan(folder, filename):
    try:
        doc = json.loads((folder/filename).read_bytes())
    except FileNotFoundError:
        return None, '缺计划'
    except (OSError, ValueError):
        return None, '计划不可读'
    if not isinstance(doc, dict) or doc.get('day') != folder.name:
        return None, '计划日期不符'
    if filename == 'plan.json':
        if _codes(doc.get('codes')):
            return doc, ''
    elif (type(doc.get('start')) is int and 0 <= doc['start'] < len(minute.SLOTS)
          and isinstance(doc.get('groups'), list) and all(_codes(group) for group in doc['groups'])):
        return doc, ''
    return None, '计划名单无效'


def _row_issues(row, day, hm):
    if not isinstance(row, dict):
        return ['缺报价']
    flags = row.get('issues')
    if not isinstance(flags, list) or not all(isinstance(x, str) and x for x in flags):
        return ['异常字段无效']
    if flags:
        return set(flags)
    stamp = row.get('quote_at')
    if not isinstance(stamp, str) or not isinstance(row.get('name'), str):
        return ['报价字段无效']
    issue = radar._issue(row, day, hm, None)
    if issue == '报价或接收时间不符':
        try:
            quoted = datetime.strptime(stamp, '%Y%m%d%H%M%S').replace(tzinfo=minute.BJ)
            received = datetime.fromisoformat(row['collected_at'])
            if received.utcoffset() != minute.BJ.utcoffset(None):
                return [issue]
            causes = []
            if received.strftime('%Y-%m-%d %H:%M') != day+' '+hm:
                causes.append('跨分钟回包')
            if quoted > received:
                causes.append('未来报价')
            if quoted.strftime('%Y-%m-%d %H:%M') < day+' '+hm:
                causes.append('过期报价')
            return causes or [issue]
        except (ValueError, TypeError):
            return ['时间无效']
    return [issue] if issue else []


def _group(folder, sub, hm, codes):
    rows = radar._rows(folder, sub, hm)
    problem = ''
    causes = Counter()
    bad = []
    if rows is None:
        problem = '整档无效' if (folder/sub/(hm.replace(':','')+'.json')).exists() else '整档缺失'
        bad = list(codes)
    else:
        for code in codes:
            reasons = _row_issues(rows.get(code), folder.name, hm)
            if reasons:
                bad.append(code)
                causes.update(reasons)
    state = problem or ('全档报价无效' if bad and len(bad) == len(codes) else
                        '部分报价无效' if bad else '有效' if codes else '无计划代码')
    reasons = [f'{reason} {n} 条' for reason, n in causes.items() if reason != '未来报价']
    if causes['未来报价']:
        reasons.insert(0, f"{causes['未来报价']} 条报价时间领先接收时间，请核对系统校时和行情源时间")
    return dict(state=state, expected=len(codes), valid=len(codes)-len(bad), missing=bad,
                causes=causes, reason=problem or '；'.join(reasons))


def _inspect(folder, hm, fixed, rotation):
    result = {}
    for label, sub, plan in [('固定', 'slots', fixed), ('轮巡', 'radar', rotation)]:
        if plan is None:
            continue
        doc, issue = plan
        if issue:
            result[label] = dict(state='计划待核', expected=None, valid=None, missing=[], causes={}, reason=issue)
            continue
        if label == '固定':
            codes = doc['codes']
        else:
            codes = radar.rotation(doc, minute.SLOTS.index(hm))
            if not codes:
                result[label] = dict(state='未排轮巡', expected=0, valid=0, missing=[], causes={}, reason='')
                continue
        result[label] = _group(folder, sub, hm, codes)
    return result


def inspect(folder, hm):
    rotation = None
    if (folder/'radar-base.json').exists() or (paths.private_jobs() and (paths.DATA/'info.csv').exists()):
        rotation = _plan(folder, 'radar-base.json')
    return _inspect(folder, hm, _plan(folder, 'plan.json'), rotation)


def replay(folder, through=None):
    """只读交易日原档和历史值守记录，through 是最后一个已结束的交易档。"""
    day = date.fromisoformat(folder.name)
    if not folder.is_dir() or exchange_calendar.is_session(day) is not True:
        raise ValueError(f'{folder} 不是已确认交易日的存档目录')
    now = minute._now().astimezone(minute.BJ)
    slots = [hm for hm in minute.SLOTS if day < now.date() or
             (day == now.date() and hm < now.strftime('%H:%M'))]
    if through is not None:
        if through not in slots:
            raise ValueError('截止时点不是已结束的交易档')
        slots = slots[:slots.index(through)+1]
    fixed = _plan(folder, 'plan.json')
    rotation = _plan(folder, 'radar-base.json')
    groups = {label: dict(expected=0, valid=0, invalid=0, states=Counter(), causes=Counter(),
                          stale_slots=0, missing_slots=[], invalid_slots=[])
              for label in ('固定', '轮巡')}
    for hm in slots:
        for label, item in _inspect(folder, hm, fixed, rotation).items():
            group = groups[label]
            state = item['state']
            group['states'][state] += 1
            if item['expected'] is None:
                group.update(expected=None, valid=None, invalid=None)
                continue
            group['expected'] += item['expected']
            group['valid'] += item['valid']
            group['invalid'] += len(item['missing'])
            group['causes'].update(item['causes'])
            group['stale_slots'] += '过期报价' in item['causes']
            if state == '整档缺失':
                group['missing_slots'].append(hm)
            elif state == '整档无效':
                group['invalid_slots'].append(hm)
    for label, plan in [('固定', fixed), ('轮巡', rotation)]:
        group = groups[label]
        group['coverage'] = group['valid']/group['expected'] if group['expected'] else None
        if plan[1]:
            group['plan_issue'] = plan[1]
    history = folder/'guard.jsonl'
    seen = set()
    unreadable = 0
    if history.is_file():
        for line in history.read_bytes().splitlines():
            try:
                record = json.loads(line)
                at = datetime.fromisoformat(record['at'])
                hm = record['minute']
                if (at.utcoffset() != minute.BJ.utcoffset(None) or at.date() != day or
                    hm not in minute.SLOTS or (at-timedelta(minutes=1)).strftime('%H:%M') != hm):
                    raise ValueError
                seen.add(hm)
            except (TypeError, KeyError, ValueError):
                unreadable += 1
    return dict(day=folder.name, through=slots[-1] if slots else None, slots=len(slots), groups=groups,
                guard_missing=[hm for hm in slots if hm not in seen], guard_invalid_records=unreadable)


def check(now):
    day, hm = str(now.date()), now.strftime('%H:%M')
    prev = (now-timedelta(minutes=1)).strftime('%H:%M')
    if hm not in minute.SLOTS and prev not in minute.SLOTS:
        return
    opened = exchange_calendar.is_session(now.date())
    if opened is None:
        raise ValueError(exchange_calendar.coverage_warning(now.date()))
    if not opened:
        return
    folder = paths.DATA/'minute'/day
    action = ''
    if hm in minute.SLOTS and 30 <= now.second <= 50:
        action = retry(now)
    if prev not in minute.SLOTS:
        return action
    result = inspect(folder,prev)
    gaps = []
    severity = 0
    for label, item in result.items():
        if not item['reason']:
            continue
        state = item['state']
        full = state != '部分报价无效'
        # 核心整档故障必须在轮巡异常持续期间立即升级。
        level = (4 if full else 3) if label == '固定' else (2 if full else 1)
        # 轮巡每分钟换一批，零星停牌或慢一拍的报价只记账，连续 15 分钟才报。
        if level == 1 and len(item['missing'])*10 < item['expected']:
            level = 0
        severity = max(severity, level)
        prefix = '核心' if label == '固定' else '轮巡'
        extent = '' if item['expected'] is None else f"缺{len(item['missing'])}/{item['expected']}"
        gaps.append(f"{prefix}{state}：{label}{extent}（{item['reason']}）")
    history = folder/'guard.jsonl'
    history.parent.mkdir(parents=True,exist_ok=True)
    last = json.loads(history.read_bytes().splitlines()[-1]) if history.is_file() and history.stat().st_size else {}
    if last.get('minute') == prev:
        return action
    count = 0
    if gaps:
        count = 1 + (last['consecutive'] if last.get('minute') == (now-timedelta(minutes=2)).strftime('%H:%M') else 0)
    with history.open('a',encoding='utf8') as f:
        f.write(json.dumps(dict(at=now.isoformat(),minute=prev,consecutive=count,severity=severity,
                                action=action,**result),ensure_ascii=False)+'\n')
    if (count == 1 and severity) or (count and count % 15 == 0) or severity > last.get('severity', 0):
        raise ValueError(f'{day} {prev} '+ '、'.join(gaps)+'，见当日 guard.jsonl')
    if not gaps and last.get('consecutive'):
        run_status.record('分钟值守','ok',f'{day} {prev} 本档报价已恢复，历史缺档见当日 guard.jsonl')
    return action


def main():
    if not paths.private_jobs():
        raise RuntimeError('未启用分钟值守')
    try:
        action = check(minute._now())
    except Exception as exc:
        os.environ['ASHARE_TASK_RUN'] = str(os.getpid())
        run_status.record('分钟值守','error',str(exc))
        if os.name == 'nt' and paths.HOME == paths.ROOT:
            with (paths.DATA/'task.log').open('ab') as output:
                subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass',
                                '-File',paths.ROOT/'scripts/notify.ps1','分钟值守'], stdout=output,timeout=15)
        raise
    if action:
        print(action)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command')
    summary = commands.add_parser('replay', help='只读核验交易日原档，输出 JSON')
    summary.add_argument('folders', nargs='+', type=Path, metavar='交易日目录')
    summary.add_argument('--through', choices=minute.SLOTS, metavar='HH:MM', help='含该已结束交易档')
    args = parser.parse_args()
    if args.command == 'replay':
        print(json.dumps([replay(folder, args.through) for folder in args.folders], ensure_ascii=False))
    else:
        main()
