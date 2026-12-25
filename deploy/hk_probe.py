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
NOTICES = {'20':'0830','21':'1135','22':'1430','23':'1630','24':'0845'}


def stamp(text):
    value = datetime.fromisoformat(text)
    if value.utcoffset() != timedelta(hours=8):
        raise ValueError('时间缺少北京时区')
    return value


def success(key, due, data, wealth, wx):
    day = str(due.date())
    if key in NOTICES:
        slot = NOTICES[key]
        name = 'preopen' if slot=='0845' else 'wealth-'+slot
        receipt = json.loads((wx/f'analysis-{due:%Y%m%d}-{name}.json').read_bytes())
        start,end = stamp(receipt['time']),stamp(receipt['finish'])
        report = 'morning' if slot=='0845' else name
        date_text,source,rows = json.loads((wx.parent/'ashare-preopen/reports'/f'{day}-{report}.json').read_bytes())
        expected = '主要依据' if slot=='0845' else 'AI 观察'
        window = 40 if slot=='0845' else 1
        if (date_text==day and source and any(label==expected and text for label,text in rows)
                and due <= start <= end < due+timedelta(minutes=window)
                and receipt['status']=='accepted' and receipt['http']==200 and receipt['has_msgid'] is True
                and type(receipt['errcode']) is int and receipt['errcode']==0 and receipt['length']>0):
            return end
        return None
    if key=='25':
        for path in (data/'ai-runs'/day).glob('close-*.json'):
            record = json.loads(path.read_bytes())
            answer = record['answer']
            if (record['prospective'] is True and record['packet']['date']==answer['date']==day
                    and all(answer[k] for k in ('summary','counter','verify','invalidate'))):
                return stamp(record['at'])
        return None
    if key == '19':
        proof = json.loads((data/'online_receipt.json').read_bytes())
        result = json.loads((data/'pages_readback.json').read_bytes())
        files = result['files']
        if (result['status'] == 'finished' and result['ok'] is True and proof['day'] == result['day'] == day
                and result['commit'] == proof['commit'] and not (data/'online_repack.pending').exists()
                and files and set(files) == set(proof['files']) - {'.nojekyll'}
                and all(r['ok'] is True and r['http'] == 200 and r['sha256'] == proof['files'][name]
                        for name,r in files.items())):
            checked = datetime.fromisoformat(result['checked_at'])
            if checked.tzinfo is not None:
                return checked.astimezone(BJ)
        return None
    if key in ('16', '17'):
        report_path = data/'automation/latest.json'
        report = json.loads(report_path.read_bytes())
        name = '分钟采样与核对' if key == '16' else '匿名盲评'
        if report['day'] == day and report['checks'][name]['ok'] is True:
            return datetime.fromtimestamp(report_path.stat().st_mtime, BJ)
        return None
    if key == '18':
        folder = data.parent.parent/'private-backup'
        proof = json.loads((folder/'verified.json').read_bytes())
        archive = folder/proof['name']
        slot = f'hongkong-{due.date().toordinal()%3}'
        # 12-24 起改存清单，此前的整包回执仍认。
        if (proof['day'] == day and proof['name'] in (slot+'.json', slot+'.tar.gz') and proof['files'] > 0
                and proof['bytes'] == archive.stat().st_size and proof['mtime'] == archive.stat().st_mtime_ns
                and archive.with_suffix('.sha256').read_text().split() == [proof['sha256'], archive.name]):
            return stamp(proof['verified'])
        return None
    if key in JOBS:
        job = JOBS[key]
        r = json.loads((data/'automation'/day/f'{due:%H%M}-{job}.json').read_bytes())
        start, end = stamp(r['start']), stamp(r['end'])
        if (r['job'] != job or type(r['code']) is not int or r['code'] != 0
                or not due <= start < due + timedelta(minutes=1) or end < start):
            return None
        if key == '05':
            if (data.parent/'core_only_enabled').is_file():
                state = json.loads((data/'mainline'/day/'status.json').read_bytes())
                return end if state.get('day') == day and state.get('status') in ('正常','部分缺失','失败') else None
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
    if key in ('09', '15'):
        r = json.loads((wx/f'analysis-{due:%Y%m%d}-preopen.json').read_bytes())
        start, end = stamp(r['time']), stamp(r['finish'])
        if (due <= start <= end < due.replace(hour=9, minute=25) and r['status'] == 'accepted'
                and type(r['errcode']) is int and r['errcode'] == 0 and r['has_msgid'] is True):
            if key == '15' and not (r.get('http') == 200 and type(r.get('length')) is int and r['length'] > 0):
                return None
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


def snapshot(plan, current_home):
    try:
        home = current_home()
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        records = {'runtime': False}
    else:
        os.environ['ASHARE_HOME'] = str(home)
        data = home/'data'
        records = collect(plan, data, data/'acceptance/wealth/W02/hongkong', Path.home()/'.ashare-wechat')
        records['runtime'] = True
    now = datetime.now(BJ).isoformat()
    records['00'] = [now, now]
    return records


if __name__ == '__main__':
    from hk_runtime import ROOT, current_home
    sys.path.insert(0, str(ROOT/'app'))
    print(json.dumps(snapshot(json.loads(sys.argv[1]), current_home)))
