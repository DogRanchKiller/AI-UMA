from datetime import datetime, timedelta
import json
import os

import pytest

from ashare import minute, paths, wealth_book, wealth_feed, wealth_market


def test_clock_range_and_future_even_without_flag():
    t = datetime.fromisoformat('2026-12-17T09:30:00+08:00')
    end = t+timedelta(milliseconds=250)
    clock = minute._clock_record(t, end, 'Thu, 17 Dec 2026 01:30:00 GMT', ['sh600001'])
    assert clock['offset_seconds'] == [-.25, 1.0]
    assert minute._clock_record(t, end, None, [])['offset_seconds'] is None
    q = dict(issues=[], quote_at='20261217093001', collected_at=end.isoformat(), price=10, amount=100, volume=10)
    assert wealth_market.quote(q, t) == (None, ['未来报价'])


def test_gap_cannot_be_filled_by_later_data(tmp_path):
    day, code = '2026-12-17', 'sh600001'
    folder = tmp_path/day
    (folder/'slots').mkdir(parents=True)
    def save(name, **record):
        (folder/name).write_text(json.dumps(dict(day=day, **record)), encoding='utf8')
    save('plan.json', codes=[code], reconstructed=False)
    save('radar-base.json', prior='2026-12-16', start=0, groups=[], history={})
    q = dict(issues=[], quote_at='20261217093100', collected_at=day+'T09:31:03+08:00',
             name='甲', preclose=10, price=10, amount=100, volume=10)
    save('slots/0931.json', minute='09:31', source='腾讯', rows={code:q})
    first = wealth_market.audit(folder, '0930', [code])
    assert first['groups']['D1持仓'][code][:3] == [1,0,1]
    assert 'slots/0931.json' not in first['files'] and not first['signals']
    assert first['gaps'][0]['price'] is None
    later = wealth_market.audit(folder, '0931')
    assert later['summary']['slots']['coverage'] == .5
    assert later['gaps'] == first['gaps']


def test_group_delays_distinguish_rotation_and_unscheduled_holdings(tmp_path):
    day = '2026-12-17'
    folder = tmp_path/day
    held, active, extra, outside, missed = [f'sh60000{i}' for i in range(1, 6)]
    def save(name, **record):
        path = folder/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(day=day, **record)), encoding='utf8')
    save('plan.json', codes=[held, active, extra], reconstructed=False)
    save('radar-base.json', prior='2026-12-16', start=0, groups=[[outside, missed]], history={})
    def quote(second):
        return dict(issues=[], quote_at='20261217093000', collected_at=day+f'T09:30:{second:02}+08:00',
                    name='甲', preclose=10, price=10, amount=100, volume=10)
    save('slots/0930.json', minute='09:30', source='腾讯', rows={held:quote(0), active:quote(4)})
    save('radar/0930.json', minute='09:30', source='腾讯', rows={outside:quote(9), missed:quote(13)})
    report = wealth_market.audit(folder, '0930', [held, missed], [held, active])
    data = wealth_feed.gap_review(dict(report, issues=[]))
    detail = data['gapDetail']
    service = detail['quoteService']
    assert detail['heldActiveOverlap'] == 1 and data['gaps'] == 1 and data['alert']
    assert service['D1持仓']['unplanned'] == 1 and service['D1持仓']['mean_delay_s'] == 0
    assert service['D1活跃计划']['valid'] == 2 and service['D1活跃计划']['mean_delay_s'] == 2
    assert service['D1活跃计划']['max_delay_s'] == 4
    assert service['普通轮巡']['symbols'] == 1 and service['普通轮巡']['mean_delay_s'] == 9
    assert service['其他重点']['coverage'] == 0 and service['其他重点']['max_delay_s'] is None


@pytest.fixture
def opening(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME' if os.name == 'posix' else 'USERPROFILE', str(tmp_path))
    key = tmp_path/'.config/uma-private/personal.key'
    key.parent.mkdir(parents=True)
    key.write_bytes(os.urandom(32))
    key.chmod(0o600)
    data = tmp_path/'data'
    day = '2026-12-17'
    for key, path in dict(HOME=tmp_path, DATA=data, DAILY=data/'daily', PAPER=data/'paper', INBOX=tmp_path/'inbox').items():
        monkeypatch.setattr(paths, key, path)
    for flag in ('private_jobs','personal_book','formal','independent','core_only'):
        (tmp_path/f'{flag}_enabled').touch()
    now = datetime.fromisoformat(day+'T09:28:20+08:00')
    monkeypatch.setattr(minute, '_now', lambda:now)
    (data/'daily'/day).mkdir(parents=True)
    rows = 'code,name\n'+''.join(f'sh60000{i},甲{i}\n' for i in range(1,7))
    (data/'info.csv').write_text(rows, 'utf8')
    (data/'daily'/day/'auction.csv').write_text(rows, 'utf8')
    (data/'minute').mkdir()
    (data/'minute/watch.txt').write_text('sh600005')
    plan = data/'decision/D1/plans'/f'{day}.json'
    plan.parent.mkdir(parents=True)
    plan.write_bytes(json.dumps(dict(version=2, day='2026-12-16', target=day, sealed='2026-12-16T20:45:00+08:00',
                                     rows=[dict(code='sh600001',held=100,qty=0),dict(code='sh600002',qty=100)])).encode())
    return data, day


def test_freeze_binds_account_scope_and_expiry_before_first_capture(opening, monkeypatch):
    data, day = opening
    folder = data/'minute'/day
    held, order = 'sh600003', 'sh600004'
    event = dict(account='personal',confirmed=True,source='manual',at=day+'T09:26:00')
    wealth_book.confirm(data,'personal',dict(event,id='open',kind='open',cash=500000,prices={held:10000},
                                             lots=[dict(code=held,qty=100,sellable=100,cost=100000)]))
    wealth_book.confirm(data,'personal',dict(event,id='order',kind='order',side='buy',code=order,qty=100,price=10000,fee=500))
    research = data/'ai_million/research'/f'{day}.json'
    research.parent.mkdir(parents=True)
    checked = '2026-12-16T21:00:00+08:00'
    p = dict(code='sh600002', action='买入', reviewed_at=checked, until=day+'T09:31:00+08:00')
    research.write_bytes(json.dumps(dict(target=day,day='2026-12-16',reviewed_at=checked,status='已有预案',
                                         reports=[dict(code=p['code'],plan=p)])).encode())
    wealth_market.freeze()
    before = wealth_market.frozen_groups(data, day)
    assert held not in (data/'quote-groups'/f'{day}.json').read_text('utf8')
    assert held not in (data/'personal/00000001.json').read_text('utf8')
    wealth_book.confirm(data,'personal',dict(event,id='cancel',kind='cancel',order='order',at=day+'T09:29:00'))
    research.write_bytes(b'{}')
    wealth_market.freeze()
    assert wealth_market.frozen_groups(data, day) == before
    assert '个人' not in (folder/'plan.json').read_text('utf8')
    batches = []
    def quotes(codes):
        batches.append(codes)
        for code in codes:
            if code == held and hm == '0931':
                continue
            row = ['']*50
            row[1:5] = ['甲',code[2:],'10','10']
            row[6], row[30], row[35] = '100','20261217'+hm+'12','10/100/1000'
            yield code,row
    monkeypatch.setattr(minute.sources,'qq_lines',quotes)
    for hm in ('0930','0931'):
        now = datetime.fromisoformat(day+'T09:'+hm[-2:]+':18+08:00')
        minute.capture(clock=lambda:now)
    assert set(batches[0]) == {held,order,'sh600001','sh600002','sh600005'}
    assert batches[1] == ['sh600006']
    report = wealth_market.audit(folder,'0931',frozen=before)
    detail = wealth_feed.gap_review(dict(report,issues=[]))['gapDetail']
    assert detail['quoteSource'] == '腾讯' and detail['frozenAt'] == day+'T09:28:20+08:00'
    service = detail['quoteService']
    assert service['个人持仓']['coverage'] == .5 and service['个人持仓']['max_consecutive'] == 1
    assert service['个人活跃计划']['valid'] == 2 and service['D1持仓']['valid'] == 2
    assert service['D1活跃计划']['valid'] == 2 and service['百万模拟活跃计划']['expected'] == 1
    assert service['百万模拟活跃计划']['reviewed_at'] == checked
    assert service['百万模拟活跃计划']['quote_at'] == day+'T09:30:12+08:00'
    assert service['百万模拟活跃计划']['collected_at'] == day+'T09:30:18+08:00'
    assert service['百万模拟活跃计划']['displayed_at'] is None
    assert service['其他重点']['symbols'] == 1 and service['普通轮巡']['mean_delay_s'] == 6
    assert service['A1持仓']['symbols'] is None and service['百万模拟持仓']['coverage'] is None
    assert held not in json.dumps(detail) and '个人持仓' not in report['groups']
    assert report['gaps'][0]['code'] == held and not report['gaps'][0]['trigger']
    (folder/'plan.json').write_bytes((folder/'plan.json').read_bytes()+b' ')
    with pytest.raises(ValueError,match='事前分组'):
        wealth_market.audit(folder,'0931',frozen=before)


def test_unsealed_or_late_accounts_never_supply_history(opening, monkeypatch):
    data, day = opening
    folder = data/'minute'/day
    with pytest.raises(ValueError,match='缺事前名单'):
        wealth_market.audit(folder,'0930')
    plan = data/'decision/D1/plans'/f'{day}.json'
    plan.write_bytes(json.dumps(dict(json.loads(plan.read_bytes()),sealed=day+'T10:00:00+08:00')).encode())
    event = dict(account='personal',confirmed=True,source='manual',id='open',kind='open',cash=10000)
    wealth_book.confirm(data,'personal',dict(event,at=day+'T09:26:00'))
    wealth_market.freeze()
    frozen = wealth_market.frozen_groups(data, day)
    report = wealth_market.audit(folder,'0930',frozen=frozen)
    assert report['quote_service']['个人持仓']['symbols'] == 0
    assert report['quote_service']['D1持仓']['symbols'] is None
    assert report['quote_service']['D1活跃计划']['status'] == '待核'
    assert report['held_active_overlap'] is None
    old = wealth_market.audit(folder,'0930')
    assert old['group_snapshot'] is None and not old['groups'] and 'D1持仓' not in old['quote_service']
    for label in ('持仓', '活跃计划'):
        assert old['quote_service'][label]['status'] == '待核'
        assert old['quote_service'][label]['coverage'] is None
    assert wealth_feed.gap_review(dict(old, issues=[]))['alert']
    monkeypatch.setattr(minute,'_now',lambda:datetime.fromisoformat('2026-12-18T10:00:00+08:00'))
    with pytest.raises(ValueError,match='事前封存窗口'):
        wealth_market.freeze()
    assert wealth_market.frozen_groups(data,'2026-12-18') is None


def test_auction_overrides_old_universe_and_wrong_day_cannot_freeze(opening):
    data, day = opening
    auction = data/'daily'/day/'auction.csv'
    rows = auction.read_text('utf8').replace('甲1', '*ST甲')
    auction.write_text('code,name,trade_date\nsh600001,甲,2026-12-16\n', 'utf8')
    with pytest.raises(ValueError, match='当天竞价'):
        wealth_market.freeze()
    auction.write_text(rows, 'utf8')
    wealth_market.freeze()
    result = wealth_market.audit(data/'minute'/day, '0930', frozen=wealth_market.frozen_groups(data,day))
    assert all('sh600001' not in ch['symbols'] for ch in result['summary'].values())
    assert result['quote_service']['D1持仓']['unplanned'] == 1
    assert result['quote_service']['D1持仓']['coverage'] is None


@pytest.mark.parametrize('matched', [True, False])
def test_personal_approval_has_own_expiry_and_ledger(opening, matched):
    data, day = opening
    wealth_book.confirm(data,'personal',dict(account='personal',confirmed=True,source='manual',id='open',kind='open',
                                             cash=1000000,at=day+'T09:25:00'))
    _, head = wealth_book.load(data,'personal')
    checked = '2026-12-16T20:50:00+08:00'
    code = 'sh600002'
    p = dict(code=code,action='买入',reviewed_at=checked,until=day+'T10:00:00+08:00',message_id='p1',
             low=900,high=1100,stop=850,check='观察',buy_pct=20)
    research = data/'ai_million/research'/f'{day}.json'
    research.parent.mkdir(parents=True)
    research.write_bytes(json.dumps(dict(target=day,day='2026-12-16',reviewed_at=checked,status='已有预案',
                                         reports=[dict(code=code,plan=p)])).encode())
    at = day+'T09:27:00'
    receipt = dict(key=['趋势','v2','personal',code],at=at,status='限定使用',reasons=[],approval='a',ledger=1,
                   expires=day+'T09:31:00',grade='有利',action='分批建仓',budget=200000,qty=100,plan_id='p1')
    context = dict(account='personal',day=day,at=at,until=day+'T09:35:00',head=head if matched else '另一版本',
                   source='内部复核',strategies={'p1':receipt})
    (data/'personal-risk').mkdir()
    (data/'personal-risk'/f'{day}.json').write_bytes(json.dumps(context).encode())
    wealth_market.freeze()
    frozen = wealth_market.frozen_groups(data,day)
    result = wealth_market.audit(data/'minute'/day,'0932',frozen=frozen)
    service = result['quote_service']
    assert service['百万模拟活跃计划']['missing'] == 3
    assert service['个人活跃计划']['missing'] == (1 if matched else 0)
    assert service['个人活跃计划']['coverage'] == (0 if matched else None)
