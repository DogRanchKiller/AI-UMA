from collections import Counter
from datetime import date, datetime, time, timedelta
import json

import pytest

from ashare import duty
from deploy import hk_schedule as schedule


def test_market_notice_only_once_in_current_minute(tmp_path):
    from types import SimpleNamespace
    from deploy import hk_runtime

    start = datetime.fromisoformat('2026-12-25T09:31:00+08:00')
    clock = [start]
    sent = []
    for flag in ('formal', 'research_jobs', 'notify', 'private_jobs'):
        (tmp_path/f'{flag}_enabled').touch()
    (tmp_path/'reader.bin').write_bytes(b'fixture')
    def deliver(receipt, key, title, url, allowed):
        assert allowed(clock[0]) and not allowed(start + timedelta(minutes=1))
        assert len(title) <= 20 and url == 'encrypted'
        receipt.touch(exist_ok=False)
        sent.append(key)
    pre = SimpleNamespace(WX=tmp_path, ROOT=tmp_path, now=lambda: clock[0],
                          link=lambda data, material: 'encrypted', deliver_notice=deliver)
    notice = dict(day=str(start.date()), minute=start.isoformat(), digest='1'*64, report=[],
                  until=(start+timedelta(minutes=1)).isoformat())
    hk_runtime.send_scout(pre, tmp_path, notice)
    hk_runtime.send_scout(pre, tmp_path, notice)
    clock[0] += timedelta(minutes=1)
    hk_runtime.send_scout(pre, tmp_path, dict(notice, digest='2'*64))
    assert len(sent) == 1


def expand(field, limit):
    if field == '*':
        return set(range(limit))
    values = set()
    for interval in field.split(','):
        ends = interval.split('-')
        values.update(range(int(ends[0]), int(ends[-1])+1))
    return values


def printed_slots(day):
    slots = Counter()
    for line in schedule.template().splitlines():
        if not line[:1].isdigit():
            continue
        minute,hour,dom,month,dow,command = line.split(maxsplit=5)
        assert dom == month == '*'
        if day.isoweekday()%7 not in expand(dow,7):
            continue
        if 'hk_runtime.py' in command:
            mode = command.partition('hk_runtime.py ')[2].split()[0]
        elif 'hk_wealth.py notify' in command:
            mode = 'notify'
        else:
            mode = 'backup' if 'hk_backup.py save' in command else 'pages'
        for h in expand(hour,24):
            for m in expand(minute,60):
                slots[h*60+m,mode] += 1
    return slots


@pytest.mark.parametrize('day,total', [(date(2026,12,21),522),(date(2026,12,18),523),
                                       (date(2026,12,19),3),(date(2026,12,20),0),
                                       (date(2026,10,1),0),(date(2026,10,2),1)])
def test_duty_coverage_from_printed_cron(day,total):
    slots = printed_slots(day)
    assert all(count == 1 for count in slots.values())
    expected = []
    start = datetime.combine(day,time(),schedule.BJ)
    for minute in range(24*60):
        clock = start + timedelta(minutes=minute)
        for mode in ('tick','guard'):
            jobs = duty.due(clock,guard=mode=='guard')
            if jobs:
                assert slots[minute,mode] == 1
            expected.extend((clock.strftime('%H:%M'),mode,job) for job in jobs)
    plan = schedule.coverage(day)
    actual = [(row['at'],row['mode'],row['job']) for row in plan['events'] if row['mode'] in ('tick','guard')]
    assert Counter(actual) == Counter(expected) and len(actual) == plan['duty_total'] == total
    if total>500:
        assert plan['counts']['capture'] == 242 and plan['counts']['guard'] == 244
        assert slots[11*60+31,'guard'] and slots[15*60+1,'guard']
        assert not slots[11*60+32,'guard'] and not slots[12*60,'tick']


def test_supplemental_windows_and_switches():
    day = date(2026,12,21)
    plan = schedule.coverage(day)
    expected = {'preopen':['08:45'], 'pages':['17:50','21:45','22:30','23:25'], 'backup':['22:45'],
                'inspect':['09:35','12:58','16:50','17:55','19:55','22:35','23:50'],
                'recover':['16:55','19:15','22:05','22:20','22:31'],
                'brief':['16:21'],
                'notify':['08:30','11:35','14:30','16:30'], 'research':['07:55','18:10','21:50'],
                'wealth.am':['09:46','09:51','09:58'], 'wealth.noon':['12:36','12:41','12:48'],
                'wealth.close':['16:26','16:31','16:38'], 'wealth.final':['19:36','19:41','19:48']}
    slots = printed_slots(day)
    for job, times in expected.items():
        assert [row['at'] for row in plan['events'] if row['job'] == job] == times
        for hm in times:
            at = time.fromisoformat(hm)
            assert slots[at.hour*60+at.minute,job.split('.')[0]] == 1
    assert schedule.coverage(date(2026,12,20))['counts'] == {'backup':1,'inspect':1,'resources':288}
    assert plan['counts']['resources'] == 288 and 'regime' not in plan['counts']
    assert not any(slots[t,'inspect'] and slots[t,'resources'] for t in range(1440))
    for day in (date(2026,12,22), date(2026,12,26)):
        night_slots = printed_slots(day)
        assert [t for t in range(1440) if night_slots[t,'regime']] == [70,190]
    lines = [s for s in schedule.template().splitlines() if s[:1].isdigit()]
    assert all('timeout -k' in s and 'state/formal_enabled' in s and 'state/private_jobs_enabled' in s for s in lines)
    assert all('notify_enabled' in s and '/usr/bin/python3 -I -B hk_runtime.py preopen' in s for s in lines if 'preopen' in s)
    assert all('publish_enabled' in s and '--day "$(date -I)"' in s for s in lines if 'hk_pages.py' in s)
    recovery = [s for s in lines if 'hk_runtime.py recover' in s]
    assert len(recovery) == 3 and all('flock -n recovery-run.lock' in s for s in recovery)
    assert all(('timeout -k 15s 8m' if s.split()[1]=='22' else 'timeout -k 15s 52m') in s for s in recovery)
    assert next(s for s in recovery if s.split()[1]=='22').startswith('5,20,31 22 * * 1-5 ')
    assert slots[22*60+15,'tick'] == slots[22*60+45,'backup'] == 1
    assert 'recover' not in schedule.coverage(date(2026,10,1))['counts']
    assert all('observer' not in s and 'replay' not in s and '@reboot' not in s for s in lines)


def test_cli_only_prints(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    schedule.main([])
    assert capsys.readouterr().out.rstrip() == schedule.template()
    schedule.main(['--date','2026-12-20'])
    events = json.loads(capsys.readouterr().out)['events']
    assert [r for r in events if r['mode'] != 'resources'] == [dict(at='22:45', mode='backup', job='backup'),
                                                              dict(at='23:50', mode='inspect', job='inspect')]
    assert not list(tmp_path.iterdir())


def test_formal_cron_coexists_with_one_day_trial():
    trial = b'* 9-16 21 12 * cd /tmp/test && python trial.py tick # ashare-links-only-20261221\n'
    other = b'# unrelated\n0 12 * * * echo local\n'
    merged = schedule.merged_cron(other+trial)
    assert merged.startswith(other+trial)
    assert schedule.merged_cron(merged)==merged
    assert schedule.merged_cron(merged,remove=True)==other+trial
    # 单日试跑已按精确行退出后，正式撤档不能把试跑重新装回去。
    assert schedule.merged_cron(merged.replace(trial,b''),remove=True)==other
    jobs = merged[len(other+trial):].decode().splitlines()
    assert jobs == [s for s in schedule.template().splitlines() if s[:1].isdigit()]
    assert all('TZ=Asia/Shanghai' in s and s.endswith('# uma-full-hk') for s in jobs)
