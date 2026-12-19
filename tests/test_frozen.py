import json
from subprocess import CompletedProcess

import pandas as pd
import pytest

from ashare import backup, daily, frozen, online, paths, patterns, rules
from helpers import make_bars, trading_days


def spec():
    row = dict(id=1, status='observe', setup='pullback',kind='mood',cond='偏弱',entry='dip',exit='weak',stop=-.07,sure=True)
    return dict(date='2025-12-01',cost=.003,dip=.97,through=.003,sample=1.,seed=0,rules=[row,dict(row,id=2,stop=-.10)])


@pytest.fixture(autouse=True)
def frozen_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'SITE', tmp_path / 'site')
    monkeypatch.setattr(paths, 'SITE_KEY', tmp_path / 'site_key.json')
    monkeypatch.setattr(paths, 'REPORTS', tmp_path)


def paired_table(diffs, *, counts=None, calendar_days=None):
    days = trading_days(calendar_days or len(diffs), pd.Timestamp('2026-12-07').date())
    counts = counts if counts is not None else [3] * len(diffs)
    rows = [dict(date=d, id=0, side='calendar', status='仅有行情') for d in days]
    for i, (d, diff) in enumerate(zip(days, diffs)):
        rows[i]['status'] = '已观察'
        rows.append(dict(date=d, id=1, side='all', status='已结算', ret=0., code='sh600020'))
        rows.extend(dict(date=d, id=1, side='list', status='已结算', ret=diff, code=f'sh60000{j}')
                    for j in range(counts[i]))
    return pd.DataFrame(rows).assign(source='rebuilt')


@pytest.mark.parametrize('p, df, expected', [(.975, 19, 2.093024), (.99, 19, 2.539483),
                         (.975, 29, 2.045230), (.995, 9, 3.249836), (1-.05/3, 19, 2.294392)])
def test_t_quantile(p, df, expected):
    assert frozen.t_quantile(p, df) == pytest.approx(expected, abs=1e-5)


@pytest.mark.parametrize('high, low, bound, status, failed', [(.01, -.005, -.00144777, '不通过', ['paired_lower_bound']),
                         (.02, .005, .00855223, '通过', [])])
def test_verdict_lower_bound_fixed_series(high, low, bound, status, failed):
    cfg = dict(spec(), evaluation=frozen.EVALUATION)
    cfg['rules'] = cfg['rules'][:1]
    table = paired_table([high]*10 + [low]*10)
    result = frozen.verdict(cfg, table)[1]
    assert (result['n_pair'], result['n_trades']) == (20, 60)
    assert result['paired_lower_bound'] == pytest.approx(bound, abs=1e-7)
    for key in ('list_day_mean', 'list_trade_mean', 'paired_day_difference', 'trimmed_list_day_mean'):
        assert result[key] == pytest.approx((high+low)/2)
    assert (result['status'], result['failed']) == (status, failed)


@pytest.mark.parametrize('n, counts', [(19, [3]*19), (20, [3]*9 + [2]*11)])
def test_verdict_insufficient_sample(n, counts):
    cfg = dict(spec(), evaluation=frozen.EVALUATION)
    cfg['rules'] = cfg['rules'][:1]
    for length, expected in [(n, '收集中'), (200, '样本不足')]:
        table = paired_table([.01]*n, counts=counts, calendar_days=length)
        assert frozen.verdict(cfg, table)[1]['status'] == expected
    pending = table[table.side == 'list'].iloc[[0]].assign(status='持有')
    row = frozen.verdict(cfg, pd.concat([table, pending]))[1]
    assert row['status'] == '等结算' and row['n_pair'] == n-1 and row['n_trades'] == sum(counts[1:])


def test_verdict_weights_and_trim_use_only_paired_days():
    cfg = dict(spec(), evaluation=frozen.EVALUATION)
    table = paired_table([.50] + [.01]*19, counts=[1] + [3]*19, calendar_days=200)
    unpaired = table[table.side == 'list'].iloc[:1].assign(date=table.date.max(), ret=9.)
    extra_day = trading_days(201, pd.Timestamp('2026-12-07').date())[-1]
    outside = table[table.date == table.date.min()].assign(date=extra_day, ret=9.)
    result = frozen.verdict(cfg, pd.concat([table, unpaired, outside]))
    row = result[1]
    assert (row['n_pair'], row['n_trades']) == (20, 58)
    assert row['list_day_mean'] == pytest.approx(.0345)
    assert row['list_trade_mean'] == pytest.approx(1.07/58)
    assert row['trimmed_list_day_mean'] == pytest.approx(.01)
    assert result[2]['status'] == '样本不足'


def test_real_live_data_matches_merges_and_handles_old_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path)
    monkeypatch.setattr(paths,'DAILY',tmp_path/'daily')
    d=paths.day_dir('2026-12-04'); d.mkdir(parents=True)
    (tmp_path/'frozen_rules.json').write_text(json.dumps(spec()))
    pd.DataFrame([dict(code='sh600001',name='甲',list='pullback',boards=0,close=10.5),
                  dict(code='sh600002',name='乙',list='first',boards=1,close=11)]).to_csv(d/'picks.csv',index=False)
    for summary in ({},{'mood':'偏弱'}):
        (d/'summary.json').write_text(json.dumps(summary))
        one,two=daily.live_data(pages={'复盘':'x'})['lists']
        assert 'trigger' not in two
        if summary:
            assert one['trigger'] == dict(base=10.5, dip_pct=97, cut_permille=997, price=10.19, cut=10.16, rule='偏弱日涨停后回调：次日回落 3% 低吸（观察对象）', note=frozen.OBSERVE_NOTE)
        else:
            assert 'trigger' not in one


def test_incremental_ledger_through_price_and_freeze_once(tmp_path,monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path); monkeypatch.setattr(paths,'REPORTS',tmp_path)
    (tmp_path/'规则.md').write_text('规则\n',encoding='utf8')
    dates=trading_days(45)
    frame=make_bars('sh600001',[10.]*45,days=dates)
    frame.loc[41,'low']=9.68  # 碰到挂价，但未穿价0.3%
    frame.loc[42,'low']=9.66
    f=patterns.signals(patterns.features(frame)); lists={'pullback':pd.DataFrame({'code':['sh600001']})}
    cfg=spec(); snap=pd.DataFrame({'code':['sh600001'],'name':['甲']})
    for i in [40,41,42,43,43]:
        frozen.update(dates[i],f,lists,'偏弱',snap,cfg)
    actual=pd.read_csv(tmp_path/'frozen_track.csv')
    assert len(actual)==len(actual.drop_duplicates(['date','id','side','code']))
    assert actual.query('id == 1 and date == @dates[40]').status.tolist()==['未触发','未触发']
    trade=actual.query('id == 1 and date == @dates[41]')
    assert list(trade.sold)==[dates[43]]*2
    assert list(trade.ret)==pytest.approx([10/9.7-1-.003]*2)
    assert '已观察 4 个交易日' in (tmp_path/'规则.md').read_text(encoding='utf8')
    first=frozen.freeze(pd.DataFrame([dict(stable=False)]),'2026-12-04')
    assert frozen.freeze(pd.DataFrame([dict(stable=True)]),'2027-01-01')==first


def test_missing_close_leaves_signal_prices_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'REPORTS', tmp_path)
    f = patterns.signals(patterns.features(make_bars('sh600001', [10.] * 40)))
    f.loc[f.index[-1], 'close'] = float('nan')
    frozen.update(f.date.iloc[-1], f, {'pullback': f[['code']].drop_duplicates()}, '偏弱', None, spec())
    trades = pd.read_csv(tmp_path/'frozen_track.csv').query("side == 'list'")
    assert len(trades) == 2 and trades[['base', 'target', 'cut']].isna().all().all()


def test_dip_reference_and_penny_boundaries():
    cfg = spec()
    for base, price, cut in [(128.20, 124.35, 123.98), (98.59, 95.63, 95.34), (7., 6.79, 6.77)]:
        quote = frozen.trigger(cfg, 'pullback', '偏弱', base)
        assert [quote[k] for k in ('base','dip_pct','cut_permille','price','cut')] == [base,97,997,price,cut]
    altered = frozen.trigger(dict(cfg, dip=.96, through=.004), 'pullback', '偏弱', 10.)
    assert [altered[k] for k in ('dip_pct','cut_permille','price','cut')] == [96,996,9.60,9.56]
    for previous, ref, opening, low, factor, fill in [
        (128.20,98.59,100.50,98.60,1.30,None), (128.20,98.59,95.60,95.60,1.30,95.60),
        (7.,7.,7.,6.77,1.16,6.79), (7.,7.,6.79,6.78,1.16,None), (7.,7.,6.79,6.77,1.16,6.79)]:
        frame = make_bars('sz001339', [previous,opening], opens=[previous,opening], lows=[previous,low])
        frame.loc[1, ['preclose','adj']] = [ref,factor]
        matrix = rules.forward(rules.prepare(patterns.features(frame)), [0])
        px = rules.buy(matrix, 'dip')[1].item()
        assert pd.isna(px) if fill is None else px == pytest.approx(fill*factor)


def test_replay_live_members_and_revalue_corrected_fill(tmp_path, monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path); monkeypatch.setattr(paths,'REPORTS',tmp_path)
    days = trading_days(35)
    frame = make_bars('sz001339', [128.2]*33+[96.,98.], days=days)
    frame.loc[33, ['preclose','open','low','high']] = [98.59,96.,95.34,97.]
    frame.loc[33:, 'adj'] = 1.30
    members = {'pullback': frame[['code']].drop_duplicates()}
    empty = {'pullback': members['pullback'].iloc[:0]}
    cfg = spec()
    def record(i, lists, source):
        frozen.update(days[i], patterns.signals(patterns.features(frame)), lists, '偏弱', None, cfg, source=source)
        return pd.read_csv(tmp_path/'frozen_track.csv').query("date == @days[32] and id == 1 and side == 'list'").iloc[0]
    row = record(32, members, 'live')
    assert row.status == '已结算' and row.source == 'live'
    assert [row.base,row.target,row.cut,row.entry_price] == pytest.approx([98.59,95.63,95.34,95.63])
    replay = record(32, empty, 'rebuilt')
    assert replay.sold == row.sold and replay.ret == row.ret
    frame.loc[33, 'low'] = 95.35
    corrected = record(33, empty, 'rebuilt')
    assert corrected.status == '未触发' and corrected.source == 'live'
    assert corrected[['entry_price','sold','ret']].isna().all()


def test_registered_evaluation_window_and_per_rule_progress(tmp_path, monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path); monkeypatch.setattr(paths,'REPORTS',tmp_path)
    cfg = spec(); cfg['date'] = '2026-12-06'
    cfg['rules'][1]['exit'] = 'hold2'
    path = tmp_path/'frozen_rules.json'; path.write_text(json.dumps(cfg))
    first = frozen.freeze(pd.DataFrame(), '2027-01-01')
    assert first['evaluation']['registered'] == '2026-12-06'
    assert {k:v for k,v in first.items() if k != 'evaluation'} == cfg
    assert frozen.freeze(pd.DataFrame(), '2027-01-02') == first == json.loads(path.read_text(encoding='utf8'))
    (tmp_path/'规则.md').write_text('规则', encoding='utf8')
    rows = [dict(date='2026-12-07',id=i,side=side,code='sh600001',status='已结算',ret=.01)
            for i,side in [(1,'list'),(1,'all'),(2,'list')]]
    rows.append(dict(date='2026-12-07',id=0,side='calendar',status='已观察'))
    pd.DataFrame(rows).to_csv(tmp_path/'frozen_track.csv', index=False)
    frozen.write_section(first)
    lines = [line for line in (tmp_path/'规则.md').read_text(encoding='utf8').splitlines() if '止损' in line and line.startswith('|')]
    assert len(lines) == 2
    assert '| 1 | 1 | +1.00% | +0.00% | 收集中（配对日 1 / 20，名单 1 / 50 笔）' in lines[0]
    assert '| 0 | 0 | — | — | 收集中（配对日 0 / 20，名单 0 / 50 笔）' in lines[1]


def test_window_closes_to_new_signals_but_last_day_can_still_settle(tmp_path, monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path); monkeypatch.setattr(paths,'REPORTS',tmp_path)
    days = trading_days(100, pd.Timestamp('2026-10-19').date())
    start = days.index('2026-12-07')
    cfg = dict(spec(), date='2026-12-06', evaluation=frozen.EVALUATION)
    frame = make_bars('sz000001',[10.]*100, days=days)
    frame.loc[start+60,'low'] = 9.65
    lists = {'pullback':frame[['code']].drop_duplicates()}
    ledger = tmp_path/'frozen_track.csv'
    i = start+59
    frozen.update(days[i], patterns.signals(patterns.features(frame.iloc[:i+1])), lists, '偏弱', None, cfg)
    settled = paired_table([-.01]*20).query("side != 'calendar'")
    pd.concat([pd.read_csv(ledger), settled]).to_csv(ledger, index=False)
    # 只有第一条够门槛，第 61 天仍收信号。
    i = start+60
    frozen.update(days[i], patterns.signals(patterns.features(frame.iloc[:i+1])), lists, '偏弱', None, cfg)
    table = pd.read_csv(ledger)
    assert table[table.side=='calendar'].date.nunique() == 61
    assert days[start+60] in set(table.loc[table.side == 'list', 'date'])
    # 亏损也停收，只看旧账本；第 60 天尚在持有，之后照常结算。
    pd.concat([table, settled.assign(id=2)]).to_csv(ledger, index=False)
    i = start+61
    frozen.update(days[i], patterns.signals(patterns.features(frame.iloc[:i+1])), lists, '偏弱', None, cfg)
    table = pd.read_csv(ledger)
    assert table.date.max() == days[start+60]
    trade = table[(table.date == days[start+59]) & (table.id == 1) & (table.side == 'list')]
    assert trade.status.item() == '已结算' and trade.sold.item() == days[start+61]


def test_settled_rows_stable_when_feature_window_slides(tmp_path):
    days = trading_days(130, pd.Timestamp('2026-10-19').date())
    s = days.index('2026-12-07')
    cfg = dict(spec(), date='2026-12-06', evaluation=frozen.EVALUATION)
    cfg['rules'] = [dict(cfg['rules'][0], exit='ext5')]
    closes = [10.] * 130
    for k, c in enumerate([10.0, 10.3, 10.6, 10.9, 11.2, 11.5, 11.8, 11.3, 10.8], 1):
        closes[s+k] = c
    opens = [closes[0]] + closes[:-1]
    lows = [min(o, c) for o, c in zip(opens, closes)]
    lows[s+1] = 9.67
    frame = make_bars('sz000001', closes, opens=opens, lows=lows, days=days)
    lists = {'pullback': frame[['code']].drop_duplicates()}
    end = s + 12
    def record(lo, hi):
        part = frame.iloc[lo:hi+1].reset_index(drop=True)
        frozen.update(days[hi], patterns.signals(patterns.features(part)), lists, '偏弱', None, cfg, source='live')
        table = pd.read_csv(tmp_path/'frozen_track.csv')
        return table.loc[(table.side == 'list') & (table.date == days[s]), ['status','sold','ret']]
    record(s-30, s)
    settled = record(s-30, end)
    assert settled.values.tolist() == [['已结算', days[s+8], pytest.approx(11.3/9.7-1-.003)]]
    # 约 120 个交易日后，f 从信号日当天开始，ma5 等滚动列不全；已结算的行不能被改写。
    assert record(s, end).values.tolist() == settled.values.tolist()


def test_frozen_impl_fingerprint_changed(tmp_path, monkeypatch):
    cfg = dict(spec(), date='2026-12-06', evaluation=frozen.EVALUATION)
    days = trading_days(2, pd.Timestamp('2026-12-07').date())
    f = patterns.features(make_bars('sz000001', [10.]*2, days=days))
    impl = tmp_path/'frozen_impl.json'
    page = tmp_path/'规则.md'
    page.write_text('规则', encoding='utf8')
    frozen.update('2026-12-06', f, {}, '一般', None, cfg)
    assert not impl.exists()
    frozen.update(days[0], f.iloc[:1], {}, '一般', None, cfg)
    original = impl.read_bytes()
    registration = json.loads(original)
    assert registration['amendment'] == frozen.AMENDMENT
    assert len(registration['code']['frozen.verdict']) == 16
    assert registration['constants']['board.LIMIT'] == '1.1'
    assert '冻结后这些计算改过' not in page.read_text(encoding='utf8')
    monkeypatch.setattr(frozen, 'AMENDMENT', dict(frozen.AMENDMENT, max_window_days=2))
    monkeypatch.setattr(patterns, 'COST', .01)
    frozen.update(days[1], f, {}, '一般', None, cfg)
    assert frozen.evaluation(cfg)['max_window_days'] == 200
    assert impl.read_bytes() == original
    assert '冻结后这些计算改过：patterns.COST' in page.read_text(encoding='utf8')
    assert '经用户同意' not in page.read_text(encoding='utf8')          # 没登记过的改动不写原因
    # 登记要和当前源码指纹对得上才写原因；同意以后又改过的不算（Onyx 12-10）
    real = frozen._fingerprint
    monkeypatch.setattr(frozen, '_fingerprint', lambda: dict(real(), code=dict(real()['code'], **{'rules.sell': 'x'})))
    monkeypatch.setitem(frozen.APPROVED_CHANGES, 'rules.sell', ('y', '测试登记'))
    frozen.update(days[1], f, {}, '一般', None, cfg)
    assert 'rules.sell' in page.read_text(encoding='utf8') and '测试登记' not in page.read_text(encoding='utf8')
    monkeypatch.setitem(frozen.APPROVED_CHANGES, 'rules.sell', ('x', '测试登记'))
    frozen.update(days[1], f, {}, '一般', None, cfg)
    assert '其中经用户同意的改动：rules.sell：测试登记' in page.read_text(encoding='utf8')


def test_passed_only_shown_in_daily_and_auction():
    from ashare import report
    cfg = spec()
    assert not frozen.passed_hints(cfg, '偏弱')
    row = cfg['rules'][0]
    cfg['rules'].append(dict(row, status='passed'))
    assert not frozen.passed_hints(cfg, '偏强')
    hints = frozen.passed_hints(cfg, '偏弱')
    assert hints == {'pullback': [rules.name(row)]}
    rows = pd.DataFrame([dict(list='pullback',code='sh600001',name='甲',pct=0,amount=0,ratio=1,label='平开')])
    for h in ({}, hints):
        text = '\n'.join(report.auction_section('2026-12-04', rows, h))
        assert (rules.name(row) in text) == bool(h)
        assert (frozen.NO_PASS in text) == (not h)


def test_private_backup_allowlist_gate_and_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path);monkeypatch.setattr(paths,'DAILY',tmp_path/'daily')
    calls=[]
    def git(*args,**kw):
        calls.append(args)
        if args[0]=='init': (kw['cwd']/'.git').mkdir()
        code=int(args[0]=='diff' or args[-1]=='refs/remotes/origin/main')
        if args[0]=='rev-parse' and args[-1]=='refs/heads/main':
            return CompletedProcess(args,0,'a'*40,'')
        return CompletedProcess(args,code,backup.REMOTE if args[0]=='remote' else '', '')
    monkeypatch.setattr(online,'_git',git)
    def verify(commit,hashes,*,repo):
        assert commit=='a'*40 and repo==tmp_path/'backup'
        assert list(hashes)==['daily/2026-12-04/market.csv']
    monkeypatch.setattr(online,'_verify_files',verify)
    backup.sync(print,'2026-12-04'); assert not calls
    (tmp_path/'backup_enabled').touch();(tmp_path/'notes.json').write_text('{}');(tmp_path/'site_key.json').touch()
    (tmp_path/'frozen_impl.json').write_bytes(b'{"test":true}')
    d=paths.day_dir('2026-12-04');d.mkdir(parents=True);(d/'market.csv').touch();(d/'password.csv').touch()
    backup.sync(print,'2026-12-04')
    repo=tmp_path/'backup'
    assert (repo/'frozen_impl.json').read_bytes() == b'{"test":true}'
    assert (repo/'notes.json').exists() and (repo/'daily/2026-12-04/market.csv').exists()
    assert not list(repo.rglob('password.csv')) and not (repo/'site_key.json').exists()
    assert any(c[0]=='commit' for c in calls) and any(c[0]=='push' for c in calls)
    calls.clear();backup.sync(print);assert any(c[0]=='push' for c in calls) and not any(c[0]=='commit' for c in calls)


def test_approved_changes_match_current_source():
    # 登记的指纹就是现在的源码：改了登记过的函数却没更新登记，这里会提醒
    code = frozen._fingerprint()['code']
    assert {k: code[k] for k in frozen.APPROVED_CHANGES} == {k: v[0] for k, v in frozen.APPROVED_CHANGES.items()}
