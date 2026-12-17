import json
from datetime import datetime

from ashare import daily, paths, plan_review, stock_file, user_picks, web_decision, web_history
from test_live_phone import _run, node


def test_stock_trail_checks_auction_and_radar_day(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    day, code = '2026-12-14', 'sh600001'
    folder = paths.day_dir(day)
    daily._write_text('code,name,trade_date,open,high,low,close,volume,preclose\n'
                      f'{code},甲,{day},10.1,11,10,10.5,300,10\n', folder/'market.csv')
    auction = 'code,name,pct,close,amount\n'
    daily._write_text(auction+f'{code},甲,1,10.1,500\n', folder/'auction.csv')
    radar = tmp_path/'minute'/day/'radar.json'
    stock = dict(valid=2, expected=3, outside=False)
    daily._write_text(json.dumps(dict(day=day, through='09:32', stocks={code:stock})), radar)
    item, = web_decision._tracking([day], {code})
    assert item['auction'][code] == 10.1 and item['samples'][code] == [2, 3, False]
    daily._write_text(auction+f'{code},甲,5,10.5,500\n', folder/'auction.csv')
    daily._write_text(json.dumps(dict(day='2026-12-15', through='09:32', stocks={code:stock})), radar)
    item, = web_decision._tracking([day], {code})
    assert item['auction'][code] is None and not item['samples']


def test_original_and_cross_day_archives(tmp_path, monkeypatch):
    for name, value in [('DATA', tmp_path), ('REPORTS', tmp_path/'pages'), ('DAILY', tmp_path/'daily')]:
        monkeypatch.setattr(paths, name, value)
    day, target, code = '2026-12-11', '2026-12-14', 'sh600001'
    lists = {'first':[code]}
    uni = dict(day=day, id=user_picks.universe_id(lists), lists=lists)
    auto = dict(plans={code:dict(trigger='dip', price=9.7)}, reasons={code:'原版'})
    html = ''.join(f'<script type="application/json" id="{k}">{json.dumps(v)}</script>'
                   for k, v in [('universe', uni), ('plan-auto', auto)])
    daily._write_text(html, paths.REPORTS/f'{day}.html')
    daily._write_text(f'list,code,name\nfirst,{code},甲\n', paths.day_dir(day)/'picks.csv')
    folder = paths.day_dir(target)
    daily._write_text(f'code,name,pct,amount,close,trade_date\n{code},甲,1,100,10.1,{day}\n', folder/'auction.csv')
    daily._write_text('day,code,minute,quote_at,price,preclose,issues,error\n'
                      f'{target},{code},09:30,20261214093010,10,10,,\n'
                      f'{target},{code},09:31,20261214093110,8,10,停牌,\n'
                      f'{target},{code},13:00,20261211130001,11,10,,\n',tmp_path/'minute'/target/'detail.csv')
    record = dict(day=day, universe=uni, picks=[code], locked_at=day+'T19:20:00+08:00', note='原备注')
    late = dict(record, locked_at=target+'T09:15:00+08:00', note='事后')
    result = plan_review.batch(day, history=True, receipts=[record,late])
    assert result['lock']['note'] == '原备注' and result['auto'] == auto
    assert result['target'] == target
    row = result['rows'][code]
    assert row['am']['low'] == 10 and row['am']['n'] == 1
    assert not {'auction','midday','pm','close'} & row.keys()
    assert not plan_review.recent([day], datetime(2026,12,14,11,40))
    assert 'am' not in plan_review.batch(day)['rows'][code]
    daily._write_text(json.dumps(record)+'\n', tmp_path/'user_picks'/'receipts.jsonl')
    before = stock_file._plans(day, day, {code:'首板'})[code]
    assert before == dict(target=target, plan=auto['plans'][code], reason='原版')
    after = stock_file._plans(day, target, {code:'首板'})[code]
    assert after['quote']['am']['n'] == 1 and 'auction' not in after['quote']
    assert '原备注' not in str(after)
    page = web_history.history_page([dict(day=day,zt=1,zb=2,dt=3,lists={})], {}, datetime(2026,12,14,18))
    assert '原备注' in page and 'plan-history' in page
    public = web_history.shared(page)
    assert '原备注' not in public and 'plan-history' not in public and 'id="duel"' not in public


@node
def test_only_known_evidence_and_no_fill_inference(tmp_path):
    states = _run(tmp_path, r'''
      const p={trigger:'dip',price:9.7,giveup:'gap',mood:'up'}, row={pre:10,prevLow:9.4,up:11};
      const bar={open:9.7,low:9.6,high:10,close:9.8,preclose:10};
      const check=planReview.check;
      return [check(p,row,{price:9.7,pct:-3},'auction','偏弱'),
              check(p,row,{price:9.69,pct:-3.1},'auction'),check(p,row,bar,'close','偏弱'),
              check(p,row,{...bar,preclose:9},'close','偏强'),check(p,row,null,'midday'),
              check({trigger:'board',giveup:'one_word'},row,{price:11,pct:10},'auction'),
              check({trigger:'board',giveup:'one_word'},row,{...bar,open:11,low:11,high:11,close:11},'close'),
              check({...p,giveup:'prevlow'},row,{...bar,low:9},'close','偏强')];''')
    assert [r[0] for r in states] == ['理由仍在','失效','分歧','数据不足','数据不足','数据不足','失效','失效']
    assert '情绪待收盘' in states[0][1] and '偏弱' not in states[0][1]


@node
def test_live_refresh_keeps_last_timely_version_and_expires(tmp_path):
    before, current, gap, next_day = _run(tmp_path, r'''
      const c='sh600001',day='2026-12-04',target='2026-12-07';
      const el=$('watch-plans');el.querySelectorAll=()=>[];el.contains=()=>false;
      const first={at:day+'T20:10:00+08:00',id:'v1',codes:[c],plans:{[c]:{trigger:'open'}},note:'原版<甲>'};
      localStorage.setItem('ashare-picks:'+day, JSON.stringify({locks:[first,{...first,at:target+'T09:15:00+08:00',note:'补记'}]}));
      S.data={...DATA,planReview:{day,target,id:'v1',rows:{[c]:{name:'甲',pre:10,up:11}},auto:{plans:{}}}};
      setClock(target+'T09:26:00');window.addEventListener=()=>{}; S.watch.start();wantBase=()=>{};
      const before=el.innerHTML;
      setClock(target+'T10:01:15');get=async()=>qq(c,10,10,'20261207100110',1000);await run('quotes');
      S.watch.render();const current=el.innerHTML;
      setClock(target+'T10:02:15');S.watch.render();const gap=el.innerHTML;
      setClock('2026-12-08T10:02:15');S.watch.render();return [before,current,gap,el.innerHTML];''')
    assert '数据不足' in before and '原版&#60;甲&#62;' in current and '补记' not in current
    assert '理由仍在' in current and '10:01:10' in current
    assert '理由仍在' not in gap and '已结束' in next_day and '原版' not in next_day
