"""由观察端经 SSH 标准输入运行。只返回任务代号、计划和成功时间。"""
import csv
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys


BJ = timezone(timedelta(hours=8))
JOBS = {'01': 'auction', '02': 'midday', '03': 'close', '04': 'close', '05': 'report', '06': 'capture'}
STAGES = {'11': 'am', '12': 'noon', '13': 'close', '14': 'final'}


def stamp(text):
    value = datetime.fromisoformat(text)
    if value.utcoffset() != timedelta(hours=8):
        raise ValueError('时间缺少北京时区')
    return value


def success(key, due, data, wealth, wx):
    day = str(due.date())
    if key in JOBS:
        job = JOBS[key]
        r = json.loads((data/'automation'/day/f'{due:%H%M}-{job}.json').read_bytes())
        start, end = stamp(r['start']), stamp(r['end'])
        if (r['job'] != job or type(r['code']) is not int or r['code'] != 0
                or not due <= start < due + timedelta(minutes=1) or end < start):
            return None
        if key == '05':
            report = json.loads((data/'automation/latest.json').read_bytes())
            if (report['day'] != day or not report['checks'] or not all(c['ok'] is True for c in report['checks'].values())):
                return None
        return end
    if key == '07':
        folder = data/'daily'/day
        marker = folder/'published.txt'
        if marker.read_text(encoding='utf8') == '已发布':
            with (folder/'market.csv').open(encoding='utf-8-sig') as f:
                if {row['trade_date'] for row in csv.DictReader(f)} == {day}:
                    return datetime.fromtimestamp(marker.stat().st_mtime, BJ)
    if key == '08':
        slot = json.loads((data/'minute'/day/'slots'/f'{due:%H%M}.json').read_bytes())
        if slot['day'] == day and slot['minute'] == due.strftime('%H:%M'):
            times = [datetime.strptime(row['quote_at'], '%Y%m%d%H%M%S').replace(tzinfo=BJ)
                     for row in slot['rows'].values() if row.get('quote_at') and not row.get('issues')]
            return max((t for t in times if due <= t < due + timedelta(minutes=1)), default=None)
    if key == '09':
        r = json.loads((wx/f'analysis-{due:%Y%m%d}-preopen.json').read_bytes())
        start, end = stamp(r['time']), stamp(r['finish'])
        if (due <= start < due.replace(hour=9, minute=25) and end >= start and r['status'] == 'accepted'
                and type(r['errcode']) is int and r['errcode'] == 0 and r['has_msgid'] is True):
            return end
    if key in STAGES:
        stage = STAGES[key]
        done = wealth/day/(stage+'.done')
        if done.read_text(encoding='utf8').startswith(f'{day} {stage} '):
            return datetime.fromtimestamp(done.stat().st_mtime, BJ)
    if key == '10':
        from ashare import online
        feed = json.loads((data/'decision'/f'{day}.json').read_bytes())
        if online.check_receipt(day, feed)[0]:
            return datetime.fromtimestamp((data/'online_receipt.json').stat().st_mtime, BJ)


def collect(plan, data, wealth, wx):
    result = {}
    for key, text in plan.items():
        due = stamp(text)
        try:
            end = success(key, due, data, wealth, wx)
        except (OSError, ValueError, KeyError, AttributeError, TypeError, csv.Error):
            end = None
        result[key] = [text, end.isoformat() if end else None]
    return result


if __name__ == '__main__':
    from hk_runtime import ROOT, current_home
    sys.path.insert(0, str(ROOT/'app'))
    home = current_home()
    os.environ['ASHARE_HOME'] = str(home)
    data = home/'data'
    plan = json.loads(sys.argv[1])
    records = collect(plan, data, data/'acceptance/wealth/W02/hongkong', Path.home()/'.ashare-wechat')
    now = datetime.now(BJ).isoformat()
    records['00'] = [now, now]
    print(json.dumps(records))
