from collections import Counter
from datetime import date, datetime, time, timedelta
import json

import pytest

from ashare import duty
from deploy import hk_schedule as schedule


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
    expected = {'preopen':['08:45'], 'pages':['21:45'], 'backup':['22:45'],
                'notify':['08:30','11:35','14:30','16:30'], 'research':['07:55','18:10','21:50'],
                'wealth.am':['09:46','09:51','09:58'], 'wealth.noon':['12:36','12:41','12:48'],
                'wealth.close':['16:26','16:31','16:38'], 'wealth.final':['19:36','19:41','19:48']}
    slots = printed_slots(day)
    for job, times in expected.items():
        assert [row['at'] for row in plan['events'] if row['job'] == job] == times
        for hm in times:
            at = time.fromisoformat(hm)
            assert slots[at.hour*60+at.minute,job.split('.')[0]] == 1
    assert schedule.coverage(date(2026,12,20))['counts'] == {'backup':1}
    lines = [s for s in schedule.template().splitlines() if s[:1].isdigit()]
    assert all('timeout -k' in s and 'state/formal_enabled' in s and 'state/private_jobs_enabled' in s for s in lines)
    assert all('notify_enabled' in s and '/usr/bin/python3 -I -B hk_runtime.py preopen' in s for s in lines if 'preopen' in s)
    assert all('publish_enabled' in s and '--day "$(date -I)"' in s for s in lines if 'hk_pages.py' in s)
    assert all('observer' not in s and 'replay' not in s and '@reboot' not in s for s in lines)


def test_cli_only_prints(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    schedule.main([])
    assert capsys.readouterr().out.rstrip() == schedule.template()
    schedule.main(['--date','2026-12-20'])
    assert json.loads(capsys.readouterr().out)['events'] == [dict(at='22:45', mode='backup', job='backup')]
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
