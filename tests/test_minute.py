import csv
import json
import sys
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from requests import ConnectionError

from ashare import bars, minute, paths, sources
from test_sources import qq


DAY = date(2026, 12, 11)
A, B, C = 'sh600001', 'sz000001', 'sz000002'


def at(hm, sec=15, day=DAY):
    return datetime.fromisoformat(f'{day}T{hm}:{sec:02d}+08:00')


def quote(code, hm, *, vol=100, amount=100000, price=10, stamp=None, name='甲', status='',
          preclose='', up='', ask='', ask_vol=''):
    v = [''] * 51
    v[1:4] = [name, code[2:], str(price)]
    v[6], v[30] = str(vol), stamp or '20261211' + hm.replace(':', '') + '08'
    v[35], v[37] = f'{price}/{vol}/{amount}', '999'
    v[40] = status
    v[4], v[47], v[19], v[20] = map(str, (preclose, up, ask, ask_vol))
    return f'v_{code}="{"~".join(v)}";'


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path / 'data')
    monkeypatch.setattr(paths, 'DAILY', paths.DATA / 'daily')
    monkeypatch.setattr(paths, 'REPORTS', tmp_path / '复盘')
    monkeypatch.setattr(minute, '_now', lambda: at('16:10'))
    monkeypatch.setattr(sources, 'trade_days', lambda *a: pytest.fail('分钟任务不能请求东财日历'))
    monkeypatch.setattr(bars, 'bs_session', lambda: pytest.fail('有本机凭据或无候选时不应请求日历'))
    d = paths.day_dir(DAY)
    d.mkdir(parents=True)
    (d / 'auction_picks.csv').write_text(f'list,code,name\nfirst,{A},甲\n', encoding='utf-8-sig')
    return paths.DATA / 'minute' / str(DAY)


def details(archive):
    with (archive / 'detail.csv').open(encoding='utf-8-sig', newline='') as f:
        return {(r['code'], r['minute']): r for r in csv.DictReader(f)}


def test_live_sampling_waits_for_quote_refresh_without_extra_requests(archive, monkeypatch):
    now = at('09:31', 3)
    calls = []

    def advance(seconds):
        nonlocal now
        now += timedelta(seconds=seconds)

    def fetch(batch):
        calls.append(now)
        stamp = '20261211093059' if now.second < 12 else '20261211093112'
        return [(A, quote(A, '09:31', stamp=stamp).split('="')[1].split('~'))]

    monkeypatch.setattr(minute, '_now', lambda: now)
    monkeypatch.setattr(minute.time, 'sleep', advance)
    monkeypatch.setattr(sources, 'qq_lines', fetch)
    minute.capture()
    minute.capture()
    assert json.loads((archive/'slots/0931.json').read_bytes())['rows'][A]['issues'] == []
    minute._collect([A], at('09:31', 0), minute._now, rotating=True)
    now = at('09:32', 36)
    minute.capture()
    assert calls == [at('09:31', 18), at('09:31', 28), at('09:32', 36)]
    assert json.loads((archive/'slots/0932.json').read_bytes())['rows'][A]['issues'] == ['过期报价']


def test_session_day_evidence_and_no_lookahead(archive, qq):
    for hm in ('09:29', '11:31', '12:30', '12:59', '15:01'):
        assert minute.capture(clock=lambda: at(hm)).startswith('跳过')
    for other in (date(2026, 12, 12), date(2026, 10, 1)):
        assert minute.capture(clock=lambda: at('10:00', day=other)).startswith('跳过')
        assert minute.check(other) is None
    assert minute.check(now=at('15:00', 59)) is None
    assert not archive.exists() and not qq[1]


@pytest.mark.parametrize('day,reason', [(date(2026, 10, 1), '非采集时段'), (date(2024, 12, 30), '待核')])
def test_stale_auction_does_not_open_holiday_or_unverified_calendar(archive, qq, day, reason):
    folder = paths.day_dir(day)
    folder.mkdir()
    (folder / 'auction_picks.csv').write_text(f'list,code,name\nfirst,{A},甲\n', encoding='utf8')
    assert reason in minute.capture(clock=lambda: at('10:00', day=day))
    assert minute.check(day) is None and not qq[1]


def test_plan_is_frozen_and_same_minute_rerun_preserves_first_sample(archive, qq, monkeypatch):
    replies, batches, _ = qq
    picks = paths.day_dir(DAY) / 'auction_picks.csv'
    picks.write_text(f'list,code,name\nfirst,{A},甲\nladder,{A},甲\nfirst,{B},*ST乙\n'
                     'first,sz300001,创业\nother,sh600002,丙\n', encoding='utf-8')
    archive.parent.mkdir()
    watch = archive.parent / 'watch.txt'
    watch.write_text(f'{A}\n{C}\nsz300001\n成本:9.99\n', encoding='utf-8')
    replies.append((200, quote(A, '09:30') + quote(C, '09:30') + quote(B, '09:30')))
    monkeypatch.setattr(minute, '_now', lambda: at('09:30'))
    assert minute.main(['capture']) == 0
    slot = archive / 'slots/0930.json'
    first = slot.read_bytes()
    rows = json.loads(first)['rows']
    assert sorted(rows) == [A, C] and rows[A]['amount'] == 100000
    assert rows[A]['collected_at'] == '2026-12-11T09:30:15+08:00' and rows[A]['quote_at'] == '20261211093008'
    assert '已留档' in minute.capture(clock=lambda: at('09:30', 45)) and slot.read_bytes() == first
    watch.write_text(f'{B}\n', encoding='utf-8')
    replies.append((200, quote(A, '09:31')))
    minute.capture(clock=lambda: at('09:31'))
    assert batches == [[A, C], [A, C]]
    checked = minute.check(now=at('16:10'))
    assert checked['expected'] == 484 and checked['valid'] == 3 and checked['issues']['缺报价'] == 1
    assert '成本' not in (archive / 'plan.json').read_text(encoding='utf-8')


def test_browser_watch_download_to_daily_plan_and_close(archive, qq, monkeypatch):
    inbox = archive.parent.parent / 'downloads'
    inbox.mkdir()
    monkeypatch.setattr(minute.user_picks, '_downloads', lambda: inbox)
    version = int(at('09:25').timestamp() * 1000)
    (inbox / f'ashare-watch-{version - 1}.json').write_text(json.dumps([B]))
    latest = inbox / f'ashare-watch-{version} (1).json'
    latest.write_text(json.dumps([C, A, C, 'sh600002']))
    (inbox / f'ashare-watch-{version + 1}.json').write_text(json.dumps([A, 'sz300001']))
    (inbox / f'ashare-watch-{version + 2}.json').write_text(json.dumps({B: {'cost': 57}}))
    archive.parent.mkdir()
    (archive.parent / 'watch.txt').write_text(B)
    (paths.day_dir(DAY) / 'auction.csv').write_text('code,name\nsh600002,ST甲\n', encoding='utf8')
    qq[0].append((200, quote(A, '09:30') + quote(C, '09:30')))
    minute.capture(clock=lambda: at('09:30'))
    assert qq[1] == [[A, B, C]]
    cached = archive.parent / 'browser-watch.json'
    assert json.loads(cached.read_text()) == {'version': version, 'codes': [A, 'sh600002', C]}
    latest.unlink()
    (inbox / f'ashare-watch-{version + 3}.json').write_text('[]')
    qq[0].append((200, quote(C, '09:31')))
    minute.capture(clock=lambda: at('09:31'))
    assert qq[1][-1] == [A, B, C]
    result = minute.check(now=at('16:10'))
    assert result['plan']['browser'] == [A, C] and result['plan']['extra'] == 2
    assert '本次纳入 2 只' in (paths.REPORTS / '分钟核对.md').read_text(encoding='utf8')
    assert minute._browser_watch(archive.parent, at('09:30'))['codes'] == []
    (inbox / f'ashare-watch-{version + 3}.json').unlink()
    assert minute._browser_watch(archive.parent, at('09:30'))['codes'] == []


@pytest.mark.parametrize('today,prior,expected', [
    ('2026-10-08', '2026-09-30', [A]),
    ('2026-10-09', '2026-09-30', []),
    ('2025-01-02', '2024-12-31', []),
    ('2024-12-31', '2024-12-30', []),
])
def test_published_list_requires_confirmed_adjacent_sessions(archive, today, prior, expected):
    current = paths.day_dir(today)
    current.mkdir()
    (current / 'midday.csv').write_text(f'code,name\n{A},甲\n', encoding='utf8')
    folder = paths.day_dir(prior)
    folder.mkdir()
    (folder / 'picks.csv').write_text(f'list,code,name\nfirst,{A},甲\n', encoding='utf8')
    (folder / 'published.txt').write_text('已发布', encoding='utf8')
    plan = minute._plan(date.fromisoformat(today))
    assert plan['codes'] == expected
    assert plan['source'] == (f'{prior} 四榜' if expected else '')


def test_open_with_midday_and_immediately_preceding_published_list(archive, qq, monkeypatch):
    d = paths.day_dir(DAY)
    (d / 'auction_picks.csv').unlink()
    prior = paths.day_dir(DAY - timedelta(days=1))
    prior.mkdir()
    (prior / 'picks.csv').write_text(f'list,code,name\nfirst,{A},甲\nfirst,{B},乙\n', encoding='utf-8')
    (prior / 'published.txt').write_text('已发布', encoding='utf-8')
    def offline():
        raise OSError('断线')

    monkeypatch.setattr(bars, 'bs_session', offline)
    assert minute.capture(clock=lambda: at('09:30')).startswith('跳过') and not qq[1]
    assert '开市待确认' in (archive.parent / 'error.log').read_text(encoding='utf-8')
    (d / 'midday.csv').write_text(f'code,name\n{A},甲\n{B},ST乙\n', encoding='utf-8')
    qq[0].append((200, quote(A, '13:00')))
    minute.capture(clock=lambda: at('13:00'))
    assert qq[1] == [[A]]


@pytest.mark.parametrize('flag', ['0', '1'])
def test_no_auction_rechecks_unknown_calendar_but_caches_confirmed_day(archive, qq, monkeypatch, flag):
    (paths.day_dir(DAY) / 'auction_picks.csv').unlink()
    archive.parent.mkdir()
    (archive.parent / 'watch.txt').write_text(A, encoding='utf-8')
    calls = []

    def query(start_date, end_date):
        calls.append((start_date, end_date))
        # 首次误回昨天的开市日，不能把它当成今天。
        row = ['2026-12-10', '1'] if len(calls) == 1 else [str(DAY), flag]
        return SimpleNamespace(error_code='0', next=lambda: True, get_row_data=lambda: row)

    monkeypatch.setattr(bars, 'bs_session', lambda: nullcontext(SimpleNamespace(query_trade_dates=query)))
    for hm in ('09:30', '09:39'):
        assert minute.capture(clock=lambda: at(hm)).startswith('跳过')
    assert not archive.exists() and not qq[1] and len(calls) == 1
    if flag == '1':
        qq[0].extend([(200, quote(A, hm)) for hm in ('09:40', '09:41')])
    for hm in ('09:40', '09:41'):
        minute.capture(clock=lambda: at(hm))
    assert calls == [(str(DAY), str(DAY))] * 2
    if flag == '1':
        assert qq[1] == [[A], [A]] and minute.check()['valid'] == 2
        assert json.loads((archive / 'plan.json').read_bytes())['confirmed_by'] == 'BaoStock 交易日历'
    else:
        assert not archive.exists() and not qq[1] and minute.check() is None


def test_full_day_coverage_lunch_auction_and_price_check_rerun(archive, qq):
    # 独立生成两个 121 点时间段，保证午休不占任何分母。
    for start in (at('09:30'), at('13:00')):
        for i in range(121):
            now = start + timedelta(minutes=i)
            qq[0].append((200, quote(A, now.strftime('%H:%M'), price=10.02)))
            minute.capture(clock=lambda: now)
    market = paths.day_dir(DAY) / 'market.csv'
    market.write_text(f'code,name,trade_date,close,volume,amount\n{A},甲,{DAY},10,100,100000\n', encoding='utf-8')
    assert minute.main(['check', '--day', str(DAY)]) == 0
    raw = (archive / 'check.json').read_bytes()
    check = json.loads(raw)
    assert check['valid'] == check['expected'] == 242 and check['coverage'] == 1
    assert check['missing_slots'] == [] and check['issues'] == {}
    assert check['compared'] == check['different'] == 1 and check['stocks'][A]['close_diff'] == .02
    assert check['volume_compared'] == check['amount_compared'] == 1
    assert check['volume_different'] == check['amount_different'] == 0
    assert '+0.02' in (paths.REPORTS / '分钟核对.md').read_text(encoding='utf-8')
    rows = details(archive)
    assert len(rows) == 242 and (A, '11:31') not in rows
    assert all(rows[A, hm]['delta_volume'] == '' for hm in ('09:30', '13:00', '14:57', '15:00'))
    assert rows[A, '13:01']['delta_volume'] == '0.0'
    assert minute.main(['check']) == 0 and (archive / 'check.json').read_bytes() == raw


def test_replay_rejects_bad_ticks_and_never_bridges_gaps(archive, qq):
    values = {'09:30': quote(A, '09:30'), '09:31': quote(A, '09:31', vol=105, amount=105200),
              '09:32': quote(A, '09:31'), '09:33': quote(A, '09:33', vol=106, amount=106000),
              '09:34': quote(A, '09:34', vol=104, amount=107000),
              '09:35': quote(A, '09:35', vol=107, amount=105900),
              '09:36': quote(A, '09:36', vol=109, amount=109000),
              '09:38': quote(A, '09:38', vol=115, amount=115000),
              '09:39': quote(A, '09:39', stamp='20261211093916'),
              '09:40': quote(A, '09:40') + quote(A, '09:40', price=99),
              '09:41': quote(A, '09:41', stamp='20261210150000'),
              '09:42': quote(A, '09:42', price='NaN'), '09:43': quote(A, '09:43', name='*ST甲'),
              '09:44': quote(A, '09:44', stamp='20261211094461'),
              '09:45': quote(A, '09:45').replace('~600001~', '~600002~')}
    for hm, text in values.items():
        qq[0].append((200, text))
        minute.capture(clock=lambda: at(hm))
    check = minute.check()
    rows = details(archive)
    assert check['valid'] == 5 and check['coverage'] == pytest.approx(5 / 242)
    assert check['stocks'][A]['stale'] == 2 and check['stocks'][A]['max_delay_seconds'] == 7
    assert rows[A, '09:31']['delta_amount'] == '5200.0' and rows[A, '09:31']['delta_volume'] == '5.0'
    assert rows[A, '09:32']['issues'] == '过期报价、重复报价'
    assert rows[A, '09:34']['issues'] == '累计量倒退' and rows[A, '09:35']['issues'] == '累计额倒退'
    assert rows[A, '09:37']['issues'] == '缺档'
    assert all(rows[A, hm]['delta_amount'] == '' for hm in ('09:33', '09:34', '09:35', '09:36', '09:38'))
    assert rows[A, '09:40']['reply_count'] == '2' and rows[A, '09:40']['price'] == ''
    for hm, why in zip(('09:39', '09:40', '09:41', '09:42', '09:43', '09:44', '09:45'),
                       ('未来报价', '回包重码', '过期报价', '价量额无效', '名称不适用', '时间无效', '截断或错码')):
        assert why in rows[A, hm]['issues']


def test_individual_coverage_split_at_lunch_and_comparable_changes(archive, qq):
    archive.parent.mkdir()
    (archive.parent / 'watch.txt').write_text(B)
    for hm in minute.SLOTS:
        text = quote(A, hm, up=11)
        if hm not in ('11:29', '11:30', '13:00', '13:01', '13:02'):
            text += quote(B, hm, stamp='20261211' + hm.replace(':', '') + '01')
        qq[0].append((200, text))
        minute.capture(clock=lambda: at(hm))
    check = minute.check()
    assert qq[1][0] == [B, A] and check['missing_slots'] == []
    a, b = check['stocks'][A], check['stocks'][B]
    assert (a['coverage'], a['longest_gap'], a['max_delay_seconds']) == (1, 0, 7)
    assert (b['coverage'], b['longest_gap'], b['max_delay_seconds']) == (237 / 242, 3, 14)
    assert a['states']['炸板'] == '未触发' and b['states']['炸板'] == '数据不足'
    assert a['states']['回封'] == a['states']['短时放量'] == '数据不足'
    assert b['states']['尾盘急跌'] == '未触发'
    report = (paths.REPORTS / '分钟核对.md').read_text(encoding='utf-8')
    assert '237/242 | 97.9% | 3 | 14 秒' in report


def test_suspension_with_current_stamp_breaks_interval(archive, qq):
    for hm, vol, status in [('10:00', 100, ''), ('10:01', 100, 'S'), ('10:02', 108, ''), ('10:03', 110, '')]:
        qq[0].append((200, quote(A, hm, vol=vol, amount=vol * 1000, status=status)))
        minute.capture(clock=lambda: at(hm))
    check = minute.check()
    rows = details(archive)
    assert check['valid'] == 3 and check['issues']['停牌'] == 1
    assert rows[A, '10:01']['price'] == '' and rows[A, '10:01']['quote_at'] == '20261211100108'
    assert rows[A, '10:02']['delta_amount'] == '' and rows[A, '10:03']['delta_volume'] == '2.0'


def test_batch_outage_and_late_response_preserve_good_batch(archive, monkeypatch):
    (paths.day_dir(DAY) / 'auction_picks.csv').write_text(
        f'list,code,name\nfirst,{A},甲\nfirst,{B},乙\n', encoding='utf-8')
    monkeypatch.setattr(minute, 'BATCH', 1)
    now = at('10:00')

    def fetch(batch):
        nonlocal now
        if batch == [A]:
            raise ConnectionError('断网')
        line = quote(B, now.strftime('%H:%M')).split('="')[1].split('~')
        if now.minute == 1:
            now += timedelta(minutes=1)
        return [(B, line)]

    monkeypatch.setattr(sources, 'qq_lines', fetch)
    minute.capture(clock=lambda: now)
    now = at('10:01')
    minute.capture(clock=lambda: now)
    check = minute.check()
    assert check['valid'] == 1 and check['issues']['断连'] == 2
    assert details(archive)[B, '10:01']['issues'] == '跨分钟回包'
    log = (archive.parent / 'error.log').read_text(encoding='utf-8')
    assert '10:00 腾讯第 1 批 1 只断连' in log and '10:01' in log and 'ConnectionError 断网' in log


def test_close_requires_valid_final_sample_and_same_day_market(archive, qq):
    market = paths.day_dir(DAY) / 'market.csv'
    market.write_text(f'code,name,trade_date,close\n{A},甲,2026-12-10,10\n', encoding='utf-8')
    qq[0].append((200, quote(A, '14:59')))
    minute.capture(clock=lambda: at('14:59'))
    assert minute.check()['market_issue'] and minute.check()['compared'] == 0
    market.write_text(f'code,name,trade_date,close,volume,amount\n{A},甲,{DAY},10,100,100000\n', encoding='utf-8')
    check = minute.check()
    assert check['end_valid'] == check['compared'] == 0 and check['stocks'][A]['last_minute'] == '14:59'
    assert check['stocks'][A]['close_diff'] is None and not check['market_issue']
    assert check['volume_compared'] == check['amount_compared'] == 0


def test_close_compares_quantity_and_amount_independently_after_repair(archive, qq):
    qq[0].append((200, quote(A, '15:00', vol=95, amount=100012.34)))
    minute.capture(clock=lambda: at('15:00'))
    assert minute.check()['market_issue'] == '本地收盘快照未到'
    market = paths.day_dir(DAY) / 'market.csv'
    header = 'code,name,trade_date,close,volume,amount\n'
    market.write_text(header + f'{A},甲,{DAY},10,100,\n', encoding='utf-8')
    first = minute.check()
    assert first['different'] == 0 and first['volume_different'] == 1
    assert first['stocks'][A]['volume_diff'] == -5 and first['stocks'][A]['amount_diff'] is None
    assert first['amount_compared'] == 0 and first['amount_different'] == 0
    report = paths.REPORTS / '分钟核对.md'
    assert '累计成交额待核' in report.read_text(encoding='utf-8') and '-5.00 | —' in report.read_text(encoding='utf-8')
    market.write_text(header + f'{A},甲,{DAY},10,95,100000\n', encoding='utf-8')
    final = minute.check(now=at('18:30'))
    assert final['volume_different'] == 0 and final['amount_compared'] == final['amount_different'] == 1
    assert final['stocks'][A]['amount_diff'] == 12.34 and '+12.34' in report.read_text(encoding='utf-8')


def test_oversized_interval_and_lost_day(archive, qq):
    checked = minute.check()
    assert checked['valid'] == 0 and checked['issues']['缺档'] == 242 and checked['plan']['reconstructed']
    qq[0].append((200, quote(A, '10:03')))
    minute.capture(clock=lambda: at('10:03'))
    qq[0].append((200, quote(A, '10:04', stamp='20261211100453')))
    minute.capture(clock=lambda: at('10:04', 55))
    checked = minute.check()
    assert checked['valid'] == 2 and checked['issues']['间隔过长'] == 1
    assert details(archive)[A, '10:04']['delta_volume'] == ''


def test_windowless_cli_appends_failure_log(archive, monkeypatch):
    archive.mkdir(parents=True)
    (archive / 'plan.json').write_text('{', encoding='utf-8')
    with monkeypatch.context() as m:
        m.setattr(sys, 'stdout', None)
        m.setattr(sys, 'stderr', None)
        m.setattr(minute, '_now', lambda: at('11:00'))
        assert minute.main(['capture']) == 1
        m.setattr(minute, '_now', lambda: at('16:10'))
        assert minute.main(['check']) == 1
    log = (archive.parent / 'error.log').read_text(encoding='utf-8')
    assert 'capture JSONDecodeError' in log and 'check JSONDecodeError' in log
