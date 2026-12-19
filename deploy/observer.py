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
          '05': '日终巡检', '06': '分钟采集任务', '07': '收盘行情日期与发布标记', '08': '分钟报价时效',
          '09': '盘前微信受理（阅读待本人核实）', '10': '正式推送回执',
          '11': '财富早盘', '12': '财富午间', '13': '财富收盘', '14': '财富晚间',
          '15': '盘前微信缺全文链接', 'runtime': '香港运行目录或交接配置',
          '16': '分钟采样质量', '17': '匿名盲评结果', '18': '香港冷备与隔离恢复', '19': '公开站点逐文件回读'}
# 预定时分和允许完成时间（分钟）。财富各档含两次补办。
SLOTS = {'01': (926, 7), '02': (1135, 15), '03': (1540, 40), '04': (1800, 35),
         '05': (2215, 30), '07': (1540, 40), '09': (845, 40), '10': (2045, 90),
         '11': (946, 20), '12': (1236, 20), '13': (1626, 20), '14': (1936, 20), '15': (845, 40),
         '16': (2215, 30), '17': (2215, 30), '19': (2145, 15)}


def schedule(now, formal=False):
    plan = {}
    if formal and (now.hour, now.minute) >= (23, 45):
        plan['18'] = now.replace(hour=22, minute=45, second=0, microsecond=0).isoformat()
    if exchange_calendar.is_session(now.date()) is not True:
        return plan
    for key, (hm, grace) in SLOTS.items():
        due = now.replace(hour=hm//100, minute=hm%100, second=0, microsecond=0)
        if now >= due + timedelta(minutes=grace) and (key not in ('10', '19') or formal):
            plan[key] = due.isoformat()
    minute = (now - timedelta(minutes=2)).replace(second=0, microsecond=0)
    hm = minute.strftime('%H%M')
    if '0930' <= hm <= '1130' or '1300' <= hm <= '1500':
        plan['06'] = plan['08'] = minute.isoformat()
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


def record(path, now, checks):
    state = json.loads(path.read_bytes()) if path.exists() else {'open': {}, 'events': []}
    opened = state['open']
    events = []
    for key, good in checks.items():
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


def run(ssh, path, formal=False, instance='ashare-accept-1215/full-1218'):
    plan = schedule(datetime.now(BJ), formal)
    try:
        records = probe(ssh, plan, instance)
    except (OSError, subprocess.SubprocessError, TypeError, ValueError, KeyError, IndexError):
        records = None
    now = datetime.now(BJ)
    checks = assess(now, plan, records)
    events = record(path, now, checks)
    for event in events:
        print(event)
    return events


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('host', nargs='?', help='已核主机密钥的 SSH 别名，省略时用本机验收连接')
    parser.add_argument('--toast', action='store_true', help='弹出 Windows 通知')
    parser.add_argument('--state', type=Path, default=Path('data/hk-observer.json'))
    parser.add_argument('--formal', action='store_true', help='正式接管后检查 Git 发布回执')
    parser.add_argument('--instance', default='ashare-accept-1215/full-1218', help='香港实例绝对路径或相对用户主目录的路径')
    args = parser.parse_args()
    if args.host:
        ssh = ['ssh', '-oBatchMode=yes', '-oStrictHostKeyChecking=yes', '--', args.host]
    else:
        from data.cloud.accept.hk import ssh
    events = run(ssh, args.state, args.formal, args.instance)
    if args.toast:
        notify(events)
