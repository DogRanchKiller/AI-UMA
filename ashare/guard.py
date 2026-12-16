"""值守当前分钟，核对已经结束的档位。只重启原采集任务，不补历史报价。"""
import json
import os
import subprocess
from collections import Counter
from datetime import timedelta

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


def inspect(folder, hm):
    plan = folder/'plan.json'
    if not plan.is_file():
        return {'issue':'无当日计划'}
    data = json.loads(plan.read_bytes())
    if data['day'] != folder.name:
        return {'issue':'计划日期不符'}
    result = {}
    fixed, issue = minute._slot(folder,hm)
    base = folder/'radar-base.json'
    groups = [('固定',data['codes'],fixed,issue)]
    if paths.private_jobs() and (paths.DATA/'info.csv').exists():
        if not base.is_file():
            result['issue'] = '缺轮巡计划'
        else:
            doc = json.loads(base.read_bytes())
            codes = radar.rotation(doc,minute.SLOTS.index(hm))
            target = folder/'radar'/(hm.replace(':','')+'.json')
            slot = json.loads(target.read_bytes()) if target.is_file() else {}
            ok = doc['day'] == slot.get('day') == folder.name and slot.get('minute') == hm
            groups.append(('轮巡',codes,slot['rows'] if ok else {},'' if ok else '轮巡缺档或错时'))
    for label,codes,rows,problem in groups:
        bad = [c for c in codes if rows.get(c,{}).get('issues') != []]
        if bad and not problem:
            causes = Counter(reason for c in bad for reason in (rows.get(c,{}).get('issues') or ['缺报价']))
            future = causes.pop('未来报价',0)
            reasons = [f'{reason} {n} 条' for reason,n in causes.items()]
            if future:
                reasons.insert(0,f'{future} 条报价时间领先接收时间，请核对系统校时和行情源时间')
            problem = '；'.join(reasons)
        result[label] = dict(expected=len(codes), missing=bad, reason=problem)
    return result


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
    gaps = [f"{k}缺{len(v['missing'])}/{v['expected']}" + (f"（{v['reason']}）" if v['reason'] else '')
            for k,v in result.items()
            if k != 'issue' and (v['reason'] or v['missing'])]
    if 'issue' in result:
        gaps.append(result['issue'])
    history = folder/'guard.jsonl'
    history.parent.mkdir(parents=True,exist_ok=True)
    last = json.loads(history.read_bytes().splitlines()[-1]) if history.is_file() and history.stat().st_size else {}
    if last.get('minute') == prev:
        return action
    count = 0
    if gaps:
        count = 1 + (last['consecutive'] if last.get('minute') == (now-timedelta(minutes=2)).strftime('%H:%M') else 0)
    with history.open('a',encoding='utf8') as f:
        f.write(json.dumps(dict(at=now.isoformat(),minute=prev,consecutive=count,action=action,**result),ensure_ascii=False)+'\n')
    if count == 1 or (count and count % 15 == 0):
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
    main()
