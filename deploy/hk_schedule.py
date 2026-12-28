"""打印香港正式实例的长期 cron 模板，或离线列出指定日期应到的任务。"""
import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby
import json
from pathlib import Path
import sys

# 构建包根目录放 hk_schedule.py 和 app/，源码则从项目根导入。
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE/'app' if (HERE/'app/ashare').is_dir() else HERE.parent))
from ashare import duty, exchange_calendar


BJ = timezone(timedelta(hours=8))
WEALTH = {'am': (9, 46), 'noon': (12, 36), 'close': (16, 26), 'final': (19, 36)}
RETRIES = (0, 5, 12)
LATE_RECOVERY = (22*60+5, 22*60+20, 22*60+31)
VENV = '../venv/bin/python -B'
TAG = '# uma-full-hk'
COMMANDS = {
    'session-review': ('test -f state/research_jobs_enabled && '
                       f'timeout -k 5s 6m {VENV} hk_runtime.py session-review >> session-review.log 2>&1'),
    'million': ('test -f state/million_writer_enabled && '
                f'flock -n million.lock timeout -k 10s 10m {VENV} hk_runtime.py million >> million.log 2>&1'),
    # tick 内部按业务加锁，90 分钟任务不应挡住下一分钟的采样或同刻其他任务。
    'tick': f'timeout -k 15s 92m {VENV} hk_runtime.py tick',
    # 分钟值守只在该分钟第 30–50 秒允许补采。延迟启动时不能跨档补跑。
    'guard': (r'guard_minute=$(date +\%H\%M) && sleep 32 && test "$guard_minute" = "$(date +\%H\%M)" && '
              f'timeout -k 10s 75s {VENV} hk_runtime.py guard'),
    'preopen': 'test -f state/notify_enabled && timeout -k 10s 20m /usr/bin/python3 -I -B hk_runtime.py preopen',
    'scout-local': ('test -f state/research_jobs_enabled && test -f state/scout_local_enabled && '
                    f'flock -n scout-local.lock timeout -k 10s 12m nice -n 10 {VENV} hk_runtime.py scout-local >> scout-local.log 2>&1'),
    'notify': (r'test -f state/notify_enabled && timeout -k 5s 55s /usr/bin/python3 -I -B hk_wealth.py '
               r'notify "$(date +\%H\%M)" >> notify.log 2>&1'),
    'research': ('test -f state/research_jobs_enabled && flock -n research-run.lock '
                 f'timeout -k 15s 50m {VENV} hk_runtime.py research >> research-run.log 2>&1'),
    'wealth': f'timeout -k 10s 11m {VENV} hk_runtime.py wealth',
    'pages': ('test -f state/publish_enabled && '
              'PYTHONPATH="$PWD/app" ../venv/bin/python -B -c "from datetime import date; '
              'from ashare.exchange_calendar import is_session; raise SystemExit(is_session(date.today()) is not True)" && '
              f'PYTHONPATH="$PWD/app" flock -n pages-readback.lock timeout -k 10s 10m {VENV} hk_pages.py '
              '--data state/data --day "$(date -I)"'),
    'backup': f'flock -n private-backup.lock timeout -k 30s 55m {VENV} hk_backup.py save',
    'recover': f'flock -n recovery-run.lock timeout -k 15s {{limit}}m {VENV} hk_runtime.py recover >> recovery.log 2>&1',
    'brief': f'timeout -k 10s 7m {VENV} hk_runtime.py brief >> recovery.log 2>&1',
    'inspect': f'flock -w 30 inspect-run.lock timeout -k 10s 4m {VENV} hk_runtime.py inspect >> inspect.log 2>&1',
    'resources': f'flock -n inspect-run.lock timeout -k 5s 110s {VENV} hk_runtime.py resources >> inspect.log 2>&1',
    'regime': f'test -f state/resource_jobs_enabled && timeout -k 15s 85m nice -n 10 {VENV} hk_runtime.py regime >> recovery.log 2>&1',
}


def week_slots(core=False, *, independent=False, unified=False):
    """ISO 星期 → 入口 → 分钟集合。集合消除周任务与交易日任务的重复唤醒。"""
    if sum((core, independent, unified)) > 1:
        raise ValueError('只能选择一种调度表')
    independent = independent or unified
    daily, weekly = duty.tables(core or independent)
    slots = {weekday: defaultdict(set) for weekday in range(1, 8)}
    for weekday, modes in slots.items():
        modes['backup'].add(22*60 + 45)
        modes['inspect'].add(23*60 + 50)
        # 只采系统计数器；和正式巡检错开。次日凌晨接续，不拖延任何收盘时段。
        if not core:
            modes['resources'].update(range(2, 24*60, 5))
        if weekday in (2, 3, 4, 5, 6):
            modes['regime'].update((60+10, 180+10))
        if weekday <= 5:
            modes['inspect'].update((9*60+35,12*60+58,16*60+50,17*60+55,19*60+55,22*60+35))
            modes['recover'].update((16*60+55,19*60+15,*LATE_RECOVERY))
            modes['brief'].add(16*60+21)
            modes['preopen'].add(8*60 + 45)
            modes['notify'].update((8*60+30, 11*60+35, 14*60+30, 16*60+30))
            modes['research'].update((7*60+55, 18*60+10, 21*60+50))
            modes['pages'].update((17*60+50,21*60+45,22*60+30,23*60+25))
            for hour, minute in WEALTH.values():
                modes['wealth'].update(hour*60 + minute + delta for delta in RETRIES)
            for times in daily.values():
                for stamp in times:
                    at = time.fromisoformat(stamp)
                    modes['tick'].add(at.hour*60 + at.minute)
            for start, end in ((9*60 + 30, 11*60 + 30), (13*60, 15*60)):
                modes['tick'].update(range(start, end+1))
                modes['guard'].update(range(start, end+2))
        if core or independent:
            keep = {'backup','inspect','recover','tick','guard','resources'}
            if unified:
                keep.update(('wealth','notify','session-review'))
                if weekday<=5:
                    from ashare.session_review import REFRESH
                    modes['notify'].update((9*60+29,22*60))
                    modes['session-review'].update(range(9*60+15,9*60+26))
                    for stamp in ('08:05','09:27','11:36','11:44',*REFRESH):
                        at = time.fromisoformat(stamp)
                        modes['session-review'].add(at.hour*60+at.minute)
            for mode in set(modes) - keep:
                del modes[mode]
        if independent:
            modes['million'].add(16*60 + 30)
        if independent and weekday <= 5:
            modes['preopen'].add(8*60 + 45)
            modes['scout-local'].add(20*60 + 15)
            modes['pages'].add(23*60 + 25)
    for weekday, stamp in weekly.values():
        at = time.fromisoformat(stamp)
        slots[weekday+1]['tick'].add(at.hour*60 + at.minute)
    return slots


def cron_field(values):
    parts = []
    for _, group in groupby(enumerate(sorted(values)), key=lambda pair: pair[1] - pair[0]):
        run = [v for _, v in group]
        parts.append(f'{run[0]}-{run[-1]}' if len(run)>1 else str(run[0]))
    return ','.join(parts)


def template(core=False, *, independent=False, unified=False):
    lines = ['# 香港正式实例。cron 守护进程使用北京时间，以下为用户 crontab 格式。',
             '# tick/guard 使用 duty 的逐任务非阻塞锁，盘前与财富分别使用 job.lock 和 wealth.lock。',
             '# 休市交易任务跳过。财富每档只在首轮、+5、+12 分钟复核，已有 done 时直接返回。',
             '# 独立观察端在另一台机器每五分钟调用 python -m deploy.observer <SSH别名> --formal。',
             '# 财富回环后台 hk_office.py 由长期服务独立管理。',
             'SHELL=/bin/sh', 'PATH=/usr/bin:/bin', 'TZ=Asia/Shanghai', 'CRON_TZ=Asia/Shanghai']
    if core:
        lines[1:5] = ['# 最小自动流程；独立目录需启用 state/core_only_enabled。']
    if independent:
        lines[1:5] = ['# 独立调度沿用最小业务流程，另需 state/independent_enabled。']
    if unified:
        lines[1:5] = ['# 统一候选在独立表上增加财富封存及摘要，新增项需 state/unified_enabled。']
    rows = defaultdict(set)
    for weekday, modes in week_slots(core, independent=independent, unified=unified).items():
        for mode, slots in modes.items():
            for hour, group in groupby(sorted(slots), key=lambda value: value//60):
                minutes = tuple(value % 60 for value in group)
                rows[mode,hour,minutes].add(weekday % 7)
    for (mode,hour,minutes), weekdays in sorted(rows.items()):
        dow = '*' if len(weekdays)==7 else cron_field(weekdays)
        fields = f'{cron_field(minutes)} {hour} * * {dow}'
        prefix = ('cd "$HOME/ashare-accept-1215/full-1218" && test -f handover.json && '
                  'test -f state/formal_enabled && test -f state/private_jobs_enabled && ')
        if core or independent or unified:
            prefix += 'test -f state/core_only_enabled && '
        if unified and mode in ('wealth','notify','session-review'):
            prefix += 'test -f state/unified_enabled && '
        if (independent or unified) and mode in ('resources','preopen','scout-local','pages','million','wealth','notify','session-review'):
            prefix += 'test -f state/independent_enabled && export UMA_SCHEDULE=independent && '
        # duty 按启动当分钟重新算 due；其他入口仅限其列出的实际时刻，避免延误后补跑旧档。
        if mode not in ('tick','guard'):
            allowed = '|'.join(f'{hour:02d}{minute:02d}' for minute in minutes)
            prefix += rf'case "$(date +\%H\%M)" in {allowed}) ;; *) exit 0 ;; esac && '
        command = COMMANDS[mode]
        if (independent or unified) and mode == 'preopen':
            command = 'timeout -k 10s 20m /usr/bin/python3 -I -B hk_runtime.py preopen >> preopen.log 2>&1'
        if mode == 'recover':
            # 22:05 让出 22:15 报告，最后一次接续须在 22:45 冷备前退出。
            command = command.format(limit=8 if hour == 22 else 52)
        lines.append(f'{fields} umask 077; export TZ=Asia/Shanghai PATH=/usr/bin:/bin; {prefix}{command} {TAG}')
    return '\n'.join(lines)


def merged_cron(original, *, remove=False, core=False, independent=False, unified=False):
    # 隔离试跑按整行精确撤档，保留其他任务的原始字节，不改全局环境。
    keep = b''.join(line for line in original.splitlines(keepends=True) if not line.rstrip().endswith(TAG.encode()))
    if remove:
        return keep
    if keep and not keep.endswith(b'\n'):
        keep += b'\n'
    return keep + b''.join(line.encode()+b'\n' for line in template(core, independent=independent, unified=unified).splitlines()
                            if line.endswith(TAG))


def installation(state, cron):
    """按实际开关选表，逐行保留重数。只返回本项目统计，不输出其他 cron 内容。"""
    core = (state/'core_only_enabled').is_file()
    independent = (state/'independent_enabled').is_file()
    unified = (state/'unified_enabled').is_file()
    mode = 'unified' if unified else 'independent' if independent else 'core' if core else 'full'
    actual = Counter(line for line in cron.splitlines() if line.rstrip().endswith(TAG.encode()))
    # 附加行可以随表预装，关闭时仍逐行核对，拒绝残缺或重复的预装表。
    extended = independent or core and any(b'UMA_SCHEDULE=independent' in row for row in actual)
    combined = unified or extended and any(b'state/unified_enabled' in row for row in actual)
    installed = 'unified' if combined else 'independent' if extended else mode
    expected = Counter(merged_cron(b'', core=installed=='core', independent=installed=='independent',
                                   unified=combined).splitlines())
    missing = [name for name in ('formal','private_jobs') if not (state/f'{name}_enabled').is_file()]
    if not (state.parent/'handover.json').is_file():
        missing.append('handover.json')
    if independent and not core:
        missing.append('core_only')
    if unified and not independent:
        missing.append('independent')
    return dict(mode=mode, installed=installed, ok=not missing and expected == actual, missing=missing,
                lines=actual.total(), absent=(expected-actual).total(), extra=(actual-expected).total())


def coverage(day, core=False, *, independent=False, unified=False):
    slots = week_slots(core, independent=independent, unified=unified)[day.isoweekday()]
    session = exchange_calendar.is_session(day)
    events = []
    start = datetime.combine(day, time(), BJ)
    for minute in sorted(set().union(*slots.values())):
        clock = start + timedelta(minutes=minute)
        for mode, times in slots.items():
            if minute not in times:
                continue
            if mode in ('tick','guard'):
                jobs = duty.due(clock, guard=mode=='guard', core=core or independent or unified)
            elif mode in ('backup','inspect','resources','regime','million') or session is True:
                jobs = [mode]
                if mode=='wealth':
                    jobs = ['wealth.'+stage for stage,(h,m) in WEALTH.items() if minute-h*60-m in RETRIES]
            else:
                continue
            events.extend(dict(at=clock.strftime('%H:%M'), mode=mode, job=job) for job in jobs)
    return dict(day=day.isoformat(), session=session, counts=dict(Counter(row['job'] for row in events)),
                duty_total=sum(row['mode'] in ('tick','guard') for row in events), events=events,
                calendar=exchange_calendar.coverage_warning(day))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument('--core',action='store_true',help='只列最小自动流程')
    profile.add_argument('--independent',action='store_true',help='最小业务流程加独立盘前和后台核验')
    profile.add_argument('--unified',action='store_true',help='独立流程加四档财富封存和摘要')
    profile.add_argument('--check',type=Path,metavar='STATE',help='按开关核对标准输入的实际任务表')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--date', type=date.fromisoformat, help='按北京时间打印计划覆盖 JSON')
    mode.add_argument('--merge', action='store_true', help='从标准输入读取现有 crontab，输出合并稿')
    mode.add_argument('--remove', action='store_true', help='从标准输入读取现有 crontab，输出撤除正式任务后的内容')
    args = parser.parse_args(argv)
    if args.check:
        if args.merge or args.remove or args.date:
            parser.error('--check 仅用于核对实装表')
        result = installation(args.check, sys.stdin.buffer.read())
        print(json.dumps(result))
        if not result['ok']:
            raise SystemExit(1)
        return
    options = dict(core=args.core, independent=args.independent, unified=args.unified)
    if args.merge or args.remove:
        sys.stdout.buffer.write(merged_cron(sys.stdin.buffer.read(),remove=args.remove,**options))
        return
    print(json.dumps(coverage(args.date,**options),ensure_ascii=False,indent=2) if args.date else template(**options))


if __name__ == '__main__':
    main()
