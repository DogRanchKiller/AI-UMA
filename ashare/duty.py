"""独立目录的北京时间任务表；同一主机只启用一套调度器。"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta

from . import exchange_calendar, paths


DAILY = {
    'morning': ('09:05',),
    'auction': ('09:26',), 'midday': ('11:35',), 'close': ('15:40','18:00'),
    'window': ('09:28','09:33','11:43','12:15','15:55','18:05','18:25','18:35','18:55'),
    'noon': ('11:50','12:30'), 'comment': ('16:05','19:10'), 'check': ('16:10','18:30'),
    'feed': ('16:35','20:45'), 'A1': ('18:20','18:46'), 'A2': ('18:30','18:50'),
    'questions': ('20:30','20:55'), 'Birch': ('21:05','21:27'), 'Cedar': ('21:13','21:30'),
    'Maple': ('21:21','21:33'), 'audit': ('21:40',), 'report': ('22:15',),
}
WEEKLY = {'cold': (4,'18:15'), 'weekly': (5,'08:30'), 'methods': (5,'10:30'), 'report': (5,'11:15')}
CORE_DAILY = {key:DAILY[key] for key in ('morning','auction','midday','close','window','noon','comment',
                                        'check','feed','A1','A2','audit','report')}
CORE_DAILY['scorecard'] = ('21:25',)
CORE_WEEKLY = {'cold':WEEKLY['cold']}
# M3 课题登记后才增加任务；登记项须写明时间、产物和所属课题。
FORWARD = {}


def tables(core):
    return (CORE_DAILY | FORWARD, CORE_WEEKLY) if core else (DAILY, WEEKLY)


def due(now, guard=False, *, core=None):
    if now.utcoffset() != timedelta(hours=8):
        raise ValueError('调度进程须使用北京时间')
    hm = now.strftime('%H:%M')
    daily, weekly = tables(paths.core_only() if core is None else core)
    jobs = [key for key,(weekday,at) in weekly.items() if now.weekday() == weekday and hm == at and not guard]
    if now.weekday() >= 5:
        return jobs
    morning = '09:30' <= hm <= ('11:31' if guard else '11:30')
    afternoon = '13:00' <= hm <= ('15:01' if guard else '15:00')
    scheduled = [] if guard else [job for job,times in daily.items() if hm in times]
    if morning or afternoon:
        scheduled.append('guard' if guard else 'capture')
    if not scheduled:
        return jobs
    session = exchange_calendar.is_session(now.date())
    if session is None:
        # is_session 已发出缺年度公告的警告。保留独立的周任务，暂停交易日任务。
        return jobs
    return jobs + scheduled if session else jobs


def command(job):
    if job in ('auction','midday','close','scorecard'):
        return ['ashare', job]
    if job in ('capture','check'):
        return ['ashare.minute',job]
    if job in ('feed','methods'):
        return ['ashare.decision_feed'] + (['weekly'] if job == 'methods' else [])
    if job == 'cold':
        return ['ashare.cloud','release']
    if job == 'guard':
        return ['ashare.guard']
    if job in ('A1','A2','Birch','Cedar','Maple','questions'):
        return ['ashare.evening',job]
    return ['ashare.automation','close' if job == 'comment' else job]


def launch(job, now):
    import fcntl
    from . import run_status
    folder = paths.DATA/'automation'/str(now.date())
    folder.mkdir(parents=True,exist_ok=True)
    stem = f'{now:%H%M}-{job}'
    receipt = folder/(stem+'.json')
    name = 'decision' if job in ('questions','feed','methods') else job
    with (paths.HOME/f'{name}.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            conflict = folder/f'{stem}.conflict-{now:%H%M%S%f}-{os.getpid()}.json'
            conflict.write_text(json.dumps(dict(job=job,start=now.isoformat(),code=1,reason='lock_busy')),encoding='utf8')
            print(f'{job} 原任务仍在执行',file=sys.stderr)
            return 1
        if receipt.exists() and json.loads(receipt.read_bytes())['code'] == 0:
            return 0
        args = command(job)
        with (folder/(stem+'.log')).open('ab') as log:
            try:
                result = subprocess.run([sys.executable,'-X','utf8','-m',*args],cwd=paths.ROOT,
                                        stdout=log,stderr=subprocess.STDOUT,pass_fds=(lock.fileno(),),
                                        timeout=55 if job in ('capture','guard') else 5400)
                code = result.returncode
            except subprocess.TimeoutExpired:
                code = 124
        detail = dict(job=job,command=args,start=now.isoformat(),end=datetime.now().astimezone().isoformat(),code=code)
        detail['reason'] = 'timeout' if code == 124 else 'failed' if code else 'ok'
        tmp = receipt.with_suffix('.tmp')
        tmp.write_text(json.dumps(detail,ensure_ascii=False),encoding='utf8')
        tmp.replace(receipt)
        if code:
            run_status.record(job,'error',f'{stem} 退出 {code}，见 data/automation/{now.date()}/{stem}.log')
            print(f'{stem} 退出 {code}',file=sys.stderr)
        return code


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('mode',choices=['tick','guard','list','run'])
    parser.add_argument('request',nargs='?')
    args = parser.parse_args()
    if args.mode == 'list':
        daily, weekly = tables(paths.core_only())
        for job in sorted(set(daily)|set(weekly)|{'capture','guard'}):
            print(job, *command(job),daily.get(job,''),weekly.get(job,''))
        return 0
    if os.name != 'posix' or paths.HOME == paths.ROOT or not paths.private_jobs():
        raise ValueError('仅用于已启用 private_jobs_enabled 的独立 Linux 目录')
    now = datetime.now().astimezone()
    if args.mode == 'run':
        stamp,job = args.request.split('-',1)
        if stamp != now.strftime('%Y%m%d%H%M') or job not in due(now,job == 'guard'):
            raise ValueError('任务已错过当分钟或不在任务表内')
        return launch(job,now)
    jobs = due(now,args.mode == 'guard')
    # 长任务不能占着分钟定时器；PID、日志和失败状态由各自的服务实例持有。
    if jobs:
        subprocess.run(['systemctl','--user','start','--no-block',
                        *(f'ashare-job@{now:%Y%m%d%H%M}-{job}.service' for job in jobs)],check=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
