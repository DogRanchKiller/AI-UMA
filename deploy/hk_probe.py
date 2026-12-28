"""由观察端经 SSH 标准输入运行。只返回任务代号、计划和成功时间。"""
import csv
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys


BJ = timezone(timedelta(hours=8))
JOBS = {'01': 'auction', '02': 'midday', '03': 'close', '04': 'close', '05': 'report', '06': 'capture'}
STAGES = {'11': 'am', '12': 'noon', '13': 'close', '14': 'final'}
NOTICES = {'20':'0830','21':'1135','22':'1430','23':'1630','24':'0845'}
UNIFIED_NOTICES = {'30':'0929','31':'2200'}


def stamp(text):
    value = datetime.fromisoformat(text)
    if value.utcoffset() != timedelta(hours=8):
        raise ValueError('时间缺少北京时区')
    return value


def previous_session(day):
    from ashare import exchange_calendar
    previous = day - timedelta(days=1)
    while exchange_calendar.is_session(previous) is False:
        previous -= timedelta(days=1)
    if exchange_calendar.is_session(previous) is not True:
        raise ValueError('上个交易日待核')
    return str(previous)


def complete_report(due, slot, source, rows):
    if not isinstance(rows,list) or not all(isinstance(row,list) and len(row)==2 and
            all(isinstance(value,str) and value.strip() for value in row) for row in rows):
        return False
    labels = [row[0] for row in rows]
    day = str(due.date())
    if slot=='0929':
        return (day+' 09:26' <= source <= day+' 09:29' and source.startswith(day+' 09:')
                and labels==['竞价复核','首选变化','观察依据','失效条件'])
    if slot=='2200':
        return source==day and labels==['次日计划','研究依据','关注条件','有效期']
    if slot in ('0830','0845'):
        if source != previous_session(due.date()):
            return False
        if slot == '0845':
            if labels[:1] == ['上日收盘']:
                return labels == ['上日收盘','主要依据','局限','今日待核','时效']
            # 原盘前版可在首行与依据之间插入价格和资金明细。
            return len(labels)>=6 and labels[-5:]==['主要依据','开盘确认','放弃条件','风险与局限','市场背景']
        first = '上日收盘'
    else:
        if slot=='1430':
            if source not in {f'{day} 14:{minute}' for minute in range(25,31)}:
                return False
        elif source != day + {'1135':' 11:30','1630':''}[slot]:
            return False
        first = '收盘统计' if slot=='1630' else '样本变化'
    return labels == [first,'AI 观察','局限','待核对']


def success(key, due, data, wealth, wx):
    day = str(due.date())
    if key in ('26', '27'):
        name = '0845-preopen' if key == '26' else '2015-scout-local'
        receipt = json.loads((data/'automation'/day/f'{name}.json').read_bytes())
        at = stamp(receipt['at'])
        if receipt['day'] != day or receipt['ready'] is not True or not due <= at < due + timedelta(minutes=1):
            return None
        if key == '26' and receipt['source'] != previous_session(due.date()):
            return None
        return at
    if key == '28':
        path = data/'automation'/day/'1630-million.json'
        result = json.loads(path.read_bytes())
        end = datetime.fromtimestamp(path.stat().st_mtime,BJ)
        if (result['day']==day and result['issues']==[] and result['reason'].strip()
                and due <= end < due+timedelta(minutes=10)):
            return end
        return None
    if key == '29':
        from ashare import exchange_calendar
        target = exchange_calendar.next_session(due.date())
        if not target:
            return None
        result = json.loads((data/'ai_million/research'/f'{target}.json').read_bytes())
        window = 60 if (data.parent/'unified_enabled').is_file() else 12
        if window == 60:
            scan = json.loads((data/'automation'/day/'2045-scout-local.json').read_bytes())
            if (not scan.get('finance_version') or result.get('study',{}).get('version') != scan['finance_version']
                    or not due <= stamp(scan['at']) <= stamp(result['reviewed_at'])):
                return None
        if (result['day']==day and result['target']==str(target) and result['reason'].strip()
                and result['model'] and result['model']!='隔离验证' and isinstance(result['reports'],list)
                and result['status']==('已有预案' if result['reports'] else '主动空仓')
                and due <= stamp(result['reviewed_at']) <= stamp(result['finished_at']) < due+timedelta(minutes=window)):
            return stamp(result['finished_at'])
        return None
    if key in NOTICES or key in UNIFIED_NOTICES:
        slot = (NOTICES | UNIFIED_NOTICES)[key]
        name = 'preopen' if slot=='0845' else 'wealth-'+slot
        receipt = json.loads((wx/f'analysis-{due:%Y%m%d}-{name}.json').read_bytes())
        start,end = stamp(receipt['time']),stamp(receipt['finish'])
        report = 'morning' if slot=='0845' else name
        date_text,source,rows = json.loads((wx.parent/'ashare-preopen/reports'/f'{day}-{report}.json').read_bytes())
        if (data.parent/'unified_enabled').is_file() and slot!='0845':
            entry = json.loads((data/'session-review'/day/'notices'/f'{due:%Y%m%d}-{name}.json').read_bytes())
            if (entry['receipt']!=receipt or entry['report']!=[date_text,source,rows]
                    or not entry['version'] or entry['version'][:10] not in rows[0][1]):
                return None
        window = 40 if slot=='0845' else 1
        if (date_text==day and complete_report(due,slot,source,rows)
                and due <= start <= end < due+timedelta(minutes=window)
                and receipt['status']=='accepted' and receipt['http']==200 and receipt['has_msgid'] is True
                and type(receipt['errcode']) is int and receipt['errcode']==0
                and type(receipt['length']) is int and 0 < receipt['length'] <= 2000):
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
            independent = (data.parent/'independent_enabled').is_file()
            if independent and not (data.parent/'core_only_enabled').is_file():
                return None
            if (data.parent/'core_only_enabled').is_file():
                # 首次报告原样保留，补核另写带时刻的回执。与 day_status._latest 取同一版。
                folder = data/'mainline'/day
                latest = max(folder.glob('status-*.json'), default=folder/'status.json')
                state = json.loads(latest.read_bytes())
                if state.get('day') != day or state.get('status') != '正常' or state.get('missing') != []:
                    return None
                checked = stamp(state['at'])
                if independent and not (due <= checked and checked.date() == end.date() == due.date()):
                    return None
                return max(end, checked)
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
        os.environ['ASHARE_HOME'] = str(home)
        if (home/'independent_enabled').is_file():
            from deploy import hk_schedule
            cron = subprocess.check_output(['crontab','-l'],timeout=5)
            if not hk_schedule.installation(home,cron)['ok']:
                raise RuntimeError('独立任务表与开关不一致')
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError):
        records = {'runtime': False}
    else:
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
