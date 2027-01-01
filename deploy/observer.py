"""在香港以外的机器定时运行，跨次保留故障，只在状态变化时报告。"""
import argparse
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import shlex
import subprocess

from ashare import exchange_calendar
from .hk_probe import BJ, stamp


LABELS = {'00': '香港连接', 'clock': '两端时钟偏差超过两分钟', 'calendar': '交易日历待更新',
          '01': '竞价任务', '02': '午间任务', '03': '首次收盘任务', '04': '晚间收盘任务',
          '05': '日终巡检及业务完整性', '06': '分钟采集任务', '07': '收盘行情日期与发布标记', '08': '分钟内至少一条有效报价',
          '09': '盘前微信受理（阅读待本人核实）', '10': '正式推送回执',
          '11': '财富早盘', '12': '财富午间', '13': '财富收盘', '14': '财富晚间',
          '15': '盘前微信缺全文链接', 'runtime': '香港运行目录或交接配置',
          '16': '分钟采样质量', '17': '匿名盲评结果', '18': '香港冷备与隔离恢复', '19': '公开站点逐文件回读',
          '20':'晨报 AI 全文受理','21':'午间 AI 全文受理','22':'尾盘 AI 全文受理',
          '23':'收盘 AI 全文受理','24':'盘前 AI 全文受理','25':'AI 收盘事前记录',
          '26':'上日收评盘前核对','27':'本地收盘初筛',
          '28':'百万模拟日结与日证','29':'百万模拟次日研究产物（独审另核）',
          'switches':'统一版必要开关','health':'健康中心业务复核',
          '30':'竞价复核全文受理','31':'次日计划全文受理',
          'bars':'日线及复权','feed':'个股补数','trend':'趋势研究','model':'模型研究',
          'decision':'决策页批次','ai':'AI 收盘数据同步','fund':'ETF 净值与全收益',
          'flow':'资金覆盖','backup':'私库日档','quality':'数据核验','d1':'D1 连续结算',
          'site':'网站发布批次','paper':'模拟账本行情','wealth':'财富收盘行情',
          'resources':'服务器资源压力','regime':'相似日历史更新'}
# 预定时分和允许完成时间（分钟）。财富各档含两次补办。
SLOTS = {'01': (926, 7), '02': (1135, 15), '03': (1540, 40), '04': (1800, 35),
         '05': (2215, 30), '07': (1540, 40), '09': (845, 40), '10': (2045, 90),
         '11': (946, 20), '12': (1236, 20), '13': (1626, 20), '14': (1936, 20), '15': (845, 40),
         '16': (2215, 30), '17': (2215, 30), '19': (2145, 15)}


CORE_KEYS = {'00','clock','calendar','runtime','01','02','03','04','05','06','07','08','18',
             'bars','feed','paper','d1','backup','quality'}


def schedule(now, formal=False, *, core=False):
    plan = {}
    if formal and (now.hour, now.minute) >= (23, 45):
        plan['18'] = now.replace(hour=22, minute=45, second=0, microsecond=0).isoformat()
    if exchange_calendar.is_session(now.date()) is not True:
        return plan
    if formal and not core:
        from .hk_probe import NOTICES
        for key,slot in {**NOTICES,'25':'1500'}.items():
            due = now.replace(hour=int(slot[:2]),minute=int(slot[2:]),second=0,microsecond=0)
            if now >= due + timedelta(minutes={'24':40,'25':90}.get(key,2)):
                plan[key] = due.isoformat()
    for key, (hm, grace) in SLOTS.items():
        if core and key not in CORE_KEYS:
            continue
        due = now.replace(hour=hm//100, minute=hm%100, second=0, microsecond=0)
        if now >= due + timedelta(minutes=grace) and (key not in ('10', '19') or formal):
            plan[key] = due.isoformat()
    minute = (now - timedelta(minutes=2)).replace(second=0, microsecond=0)
    hm = minute.strftime('%H%M')
    if '0930' <= hm <= '1130' or '1300' <= hm <= '1500':
        plan['06'] = plan['08'] = minute.isoformat()
    return plan


def independent_plan(now, home, *, required=False):
    from ashare import paths
    if exchange_calendar.is_session(now.date()) is not True:
        return {}
    slots = {'26': (845, 40)}
    if (home/'unified_enabled').is_file():
        from .hk_probe import STAGES, NOTICES, UNIFIED_NOTICES
        slots.update({key: SLOTS[key] for key in STAGES})
        if required or (home/'notify_enabled').is_file() and (home/'relay_enabled').is_file():
            slots.update({key: (int(hm), 2) for key, hm in (NOTICES | UNIFIED_NOTICES).items() if key != '24'})
    elif (home/'notify_enabled').is_file() and (home/'preopen_notify_enabled').is_file():
        slots['24'] = (845, 40)
    million = required or (home/'million_writer_enabled').is_file()
    if million:
        slots['28'] = (1630, 10)
    if required or (home/'research_jobs_enabled').is_file() and (home/'scout_local_enabled').is_file() and not paths.paused(now.date()):
        slots['27'] = (2015, 12)
        if million and (required or (home/'million_relay_enabled').is_file()):
            slots['29'] = (2045, 60) if (home/'unified_enabled').is_file() else (2015, 12)
    if (home/'publish_enabled').is_file():
        slots['19'] = (2325, 10)
    plan = {}
    for key, (hm, grace) in slots.items():
        due = now.replace(hour=hm//100, minute=hm%100, second=0, microsecond=0)
        if now >= due + timedelta(minutes=grace):
            plan[key] = due.isoformat()
    return plan


def probe(ssh, plan, instance='ashare-accept-1215/full-1218'):
    command = ('cd -- '+shlex.quote(instance)+' && ../venv/bin/python -B - '
               + shlex.quote(json.dumps(plan)))
    result = subprocess.run([*ssh, command], input=Path(__file__).with_name('hk_probe.py').read_bytes(),
                            capture_output=True, timeout=100, check=True)
    records = json.loads(result.stdout)
    if not isinstance(records, dict) or type(records.get('runtime')) is not bool:
        raise ValueError('缺少运行目录检查结果')
    if records.keys() != ({'00', 'runtime'} | (set(plan) if records['runtime'] else set())):
        raise ValueError('观察回包缺项')
    stamp(records['00'][1])
    return records


def assess(now, plan, records):
    checks = {'00': records is not None, 'calendar': not exchange_calendar.coverage_warning(now.date())}
    if records is None:
        return checks
    remote = stamp(records['00'][1])
    checks['clock'] = abs(remote - now) <= timedelta(minutes=2)
    if not checks['clock']:
        return checks
    checks['runtime'] = records.get('runtime', True)
    if not checks['runtime']:
        return checks
    for key, expected in plan.items():
        try:
            planned, last = records[key]
            end = stamp(last)
            checks[key] = (planned == expected and end.date() == now.date()
                           and stamp(expected) <= end <= remote)
        except (KeyError, ValueError, TypeError):
            checks[key] = False
    # 任务未成功时它的输出无法另作判断，保留已有报警直到再次验到有效产物。
    for task, product in [('06', '08'), ('03', '07'), ('09', '15')]:
        if checks.get(task) is False:
            checks.pop(product, None)
    return checks


def record(path, now, checks, *, core=False, extra=()):
    state = json.loads(path.read_bytes()) if path.exists() else {'open': {}, 'events': []}
    opened = state['open']
    events = []
    if core:
        allowed = CORE_KEYS.union(extra)
        for key in sorted(opened.keys() - allowed):
            del opened[key]
            events.append('已停用 '+LABELS[key])
    for key, good in checks.items():
        if core and key not in allowed:
            continue
        # 固定档和分钟抽查按日核验。次日同名任务不能证明前日已补齐，连接故障则持续跟踪。
        if key in opened and key.isdigit() and key != '00' and opened[key][:10] < str(now.date()):
            first = opened.pop(key)
            state.setdefault('unverified', {}).setdefault(first[:10], {})[key] = first
        if good and key in opened:
            del opened[key]
            events.append('恢复 '+LABELS[key])
        elif not good and key not in opened:
            opened[key] = now.isoformat()
            events.append('首报 '+LABELS[key])
    state['checked'] = now.isoformat()
    state['events'].extend([state['checked'], event] for event in events)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf8')
    tmp.replace(path)
    return events


def send_day(pre, now, report):
    window = None
    if isinstance(report, dict):
        window, report = report['window'], report['report']
    day, _, rows = report
    status = rows[0][1]
    code = {'正常':'ok','部分缺失':'partial','失败':'failed'}[status]
    key = f'mainline-{now:%Y%m%d}-{code}'
    receipt = pre.WX/f'{key}.json'
    # 恢复进程已有 8 分钟硬时限；按启动档记账，不能把迟到的补发算进下一档。
    until = {'22:20':'22:28', '22:31':'22:39'}
    try:
        if pre.recorded(receipt):
            return
    except ValueError as exc:
        # 日终子进程的输出进入本档 report.log 或 recovery.log。
        print(key, str(exc), flush=True)
        return
    except RuntimeError:
        window = window or now.strftime('%H:%M')
        if window not in until:
            raise
        pre.recorded(receipt, retry_window=window)

    def allowed(clock):
        hm = clock.strftime('%H:%M')
        return (str(clock.date()) == day and hm >= '22:15'
                and (window is None or window in until and window <= hm < until[window])
                and not (pre.WX/'trial-1217/confirmed').exists()
                and all((pre.STATE/f'{flag}_enabled').is_file() for flag in ('formal','private_jobs','notify','core_only')))

    if not allowed(now):
        raise ValueError('未启用当日日终通知或不在时窗')
    url = pre.link(report, (pre.ROOT/'reader.bin').read_bytes())
    options = {'retry_window':window} if window else {}
    title = f'技术巡检·{status}·{day}' if (pre.STATE/'unified_enabled').is_file() else f'主线{status}·{day}成绩单'
    pre.deliver_notice(receipt, key, title, url, allowed, **options)


def send_changes(pre, now):
    """微信只报状态变化；交接前错过的固定时段保留在巡检，不补发。"""
    day = str(now.date())
    folder = pre.DATA/'automation'/day
    state = pre.read(folder/'incidents.json')
    report = pre.read(folder/f'{datetime.fromisoformat(state["checked"]):%H%M}-inspect.json')
    previous = pre.DATA/'automation/alert-state.json'
    known = pre.read(previous) if previous.exists() else {}
    if (pre.STATE/'core_only_enabled').is_file():
        if known.keys() - CORE_KEYS:
            pre.dump(previous, {k:v for k,v in known.items() if k in CORE_KEYS})
        return  # 当日缺口统一由 report 通知
    enabled = datetime.fromtimestamp((pre.STATE/'formal_enabled').stat().st_mtime, now.tzinfo)
    active = {k for k in state['open'] if k != 'calendar' and LABELS[k] in report['checks'] and
              (k not in report['plan'] or stamp(report['plan'][k]) >= enabled)}
    # 每天的固定时段单独记账；持续的数据缺口跨日只报一次。
    notified = {key for key, stamp in known.items() if stamp == day or not key.isdigit()}
    checks = report['checks']
    updated = active | {k for k in notified if LABELS[k] not in checks}
    fresh = sorted(updated - notified)
    resolved = sorted(notified - updated)
    if not fresh and not resolved:
        return
    def allowed(clock):
        return (clock.date() == now.date() and not (pre.WX/'trial-1217/confirmed').exists()
                and all((pre.STATE/f'{flag}_enabled').is_file() for flag in ('formal','private_jobs','notify')))
    if not allowed(pre.now()):
        raise ValueError('未启用本人通知')
    details = report.get('details', {})
    rows = []
    if fresh:
        rows.append(['新增待核', '、'.join(LABELS[k] for k in fresh)])
        rows.extend([LABELS[k],details[k]] for k in fresh if details.get(k))
    if resolved:
        rows.append(['已恢复', '、'.join(LABELS[k] for k in resolved)])
    rows.append(['影响与进度', f'当前还有 {len(updated)} 项待核。缺数据的分析保留待核标记，其他任务继续。实时窗口过后不倒填。'])
    key = f'incident-{now:%Y%m%d}-{len(state["events"])}'
    text = f'运行巡检·新增{len(fresh)}项恢复{len(resolved)}项'
    receipt = pre.WX/f'{key}.json'
    url = pre.link([day, day, rows], (pre.ROOT/'reader.bin').read_bytes())
    pre.deliver_notice(receipt, key, text, url, allowed, retry_rejection=True)
    pre.dump(previous, {k:day for k in updated})


def notify(events):
    if not events:
        return
    script = r'''
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text>香港运行监测</text><text>' + [Security.SecurityElement]::Escape($env:OBSERVER_EVENTS) + '</text></binding></visual></toast>')
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
'''
    subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                   env=dict(os.environ, OBSERVER_EVENTS='，'.join(events)), timeout=15, check=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)


def run(ssh, path, formal=False, instance='ashare-accept-1215/full-1218', *, core=False):
    started = datetime.now(BJ)
    plan = schedule(started, formal, core=core)
    try:
        records = probe(ssh, plan, instance)
    except (OSError, subprocess.SubprocessError, TypeError, ValueError, KeyError, IndexError):
        records = None
    now = datetime.now(BJ)
    if started.date() != now.date():
        # 跨午夜返回的上一日回包只判连接、时钟和运行目录。
        plan = {}
    checks = assess(now, plan, records)
    events = record(path, now, checks, core=core)
    for event in events:
        print(event)
    return [event for event in events if not event.startswith('已停用 ')]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('host', nargs='?', help='已核主机密钥的 SSH 别名，省略时用本机验收连接')
    parser.add_argument('--toast', action='store_true', help='弹出 Windows 通知')
    parser.add_argument('--state', type=Path, default=Path('data/hk-observer.json'))
    parser.add_argument('--formal', action='store_true', help='正式接管后检查 Git 发布回执')
    parser.add_argument('--core', action='store_true', help='独立观察端只检查最小流程')
    parser.add_argument('--instance', default='ashare-accept-1215/full-1218', help='香港实例绝对路径或相对用户主目录的路径')
    args = parser.parse_args()
    if args.host:
        client = str(Path(os.environ['SystemRoot']) / 'System32/OpenSSH/ssh.exe') if os.name == 'nt' else 'ssh'
        ssh = [client, '-oBatchMode=yes', '-oStrictHostKeyChecking=yes', '--', args.host]
    else:
        from data.cloud.accept.hk import ssh
    events = run(ssh, args.state, args.formal, args.instance, core=args.core)
    if args.toast:
        notify(events)
