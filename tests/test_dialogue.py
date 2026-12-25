import json
import shutil
import subprocess

import pytest

from ashare import dialogue, paths


@pytest.mark.skipif(not shutil.which('node'),reason='需要 Node 运行问答脚本')
def test_dialogue_subject_order_followups_and_ambiguity():
    probe = '''
    const assert=require('node:assert/strict');
    class Element {
      children=[];
      append(n){this.children.push(n)}
      replaceChildren(){this.children=[]}
      setAttribute(){}
      getBoundingClientRect(){return {top:0}}
    }
    const els={};
    const el=id=>els[id]??=new Element();
    global.document={createElement:()=>new Element(),getElementById:el};
    global.location={hash:''};
    const stock=name=>({name,nets:[1],close:10,ma20:9,r20:5,high20:12,vx:1.3,change:[10,9.8,9,9,9.9,9.5]});
    const tieliu=stock('铁流股份');tieliu.change[4]=9.4;tieliu.change[14]=1;
    el('evidence').textContent=JSON.stringify({day:'2026-12-15',days:['2026-12-15'],sources:['东财'],linked:[],
      stocks:{sh600171:stock('上海贝岭'),sh603926:tieliu,sh600000:stock('浦发银行'),sh600001:stock('上海测试')},
      history:{'2026-12-15':{source:'东财',sectors:{甲:{net_yuan:180000000,inflow:1,covered:2},乙:{net_yuan:null,inflow:3,covered:3}}},
        '2026-12-11':{source:'新浪',sectors:{乙:{net_yuan:null,inflow:3,covered:3}},rows:{sh600171:[8,2,30000]},morning:{sh600171:-10000}}},
      groups:{},plans:[],minutes:[],events:[],notes:[],blind:{rows:[]}});
    const fs=require('node:fs');
    for(const file of ['trade-cost','stock-entry']) require('node:vm').runInThisContext(fs.readFileSync('./ashare/assets/'+file+'.js','utf8'));
    require('./ashare/assets/dialogue.js');
    function ask(text,expected,pattern){
      el('question').value=text;
      el('ask').onsubmit({preventDefault(){}});
      const lines=el('answer').children;
      assert.deepEqual(lines.filter(x=>x.className==='subject').map(x=>x.textContent.match(/[0-9]{6}/)[0]),expected,text);
      if(pattern) assert.match(lines.slice(1).map(x=>x.textContent).join(' '),pattern);
      else if(!expected.length) assert.match(lines[1].textContent,/请核对/);
    }
    ask('铁流股份和上海贝岭，第一只的风险是什么？',['603926'],/盘中跌破前低，收盘已收回/);
    ask('后者呢？',['600171']); ask('资金呢？',['600171']); ask('前者呢？',['603926']);
    ask('上海贝岭和603926比较',['600171','603926']); ask('第二只呢',['603926']);
    ask('铁流股份和sh600171比较',['603926','600171']);
    ask('600171和铁流股份，前者的走势',['600171']);
    ask('换成浦发银行',['600000']); ask('后者呢？',[]);
    ask('上海风险',[]); ask('sz600171风险',[]);
    ask('12月15日主力资金流入最多的是哪些行业？',[],/可核 1\\/2.*甲.*1.80 亿元/);
    ask('12月11日呢',[],/新浪只核个股/);
    ask('净入家数呢',[],/乙.*净入 3\\/3/);
    ask('上海贝岭和铁流股份，哪只更适合低吸？',['600171','603926'],/回调低吸.*未满足：回踩收回、缩量/);
    ask('前者呢',['600171'],/回调低吸/);
    ask('12月11日资金',['600171'],/上午 −1.00 万元，午后 4.00 万元/);
    ask('后者呢',['603926'],/缺该股收盘档/);
    ask('12月14日低吸呢',['603926'],/不能套用最新/);
    ask('最新呢',['603926'],/回调低吸/);
    ask('换成浦发银行估值',['600000'],/市盈率待核/);
    '''
    subprocess.run(['node','-e',probe],cwd=paths.ROOT,check=True,timeout=15)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding='utf8')


def test_plan_keeps_sealed_reason_and_exact_target(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    path = tmp_path/'decision/D1/plans/2026-12-14.json'
    plan = dict(day='2026-12-11', target='2026-12-14', sealed='2026-12-13T13:00:00+08:00',
                dataTime='2026-12-11T18:00', version=2, rows=[], scan={'sh600001':'回调','sh600002':''})
    save(path, plan)
    data = {'market':{'2026-12-15':{'rows':{'sh600001':[0,0,10]}}}}
    p, = dialogue._plans(data, '2026-12-15', [])
    assert p['rows']['sh600001'][:2] == ['未进详评 · 回调', None]
    assert p['missing'] == 2 and not p['examples']
    data['market']['2026-12-14'] = dict(quote='腾讯', rows={'sh600001':[0,0,0], 'sh600002':[0,0,3]})
    p, = dialogue._plans(data, '2026-12-15', [])
    assert (p['missing'], p['skipped'], p['positive'], p['examples']) == (0,2,1,['sh600002'])
    plan['dataTime'] = '2026-12-13T13:01'
    save(path, plan)
    assert not dialogue._plans(data, '2026-12-15', [])


def test_event_followup_uses_first_seen_not_publication(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    key = 'sh600001'
    d = '2026-12-11'
    feed = dict(day=d, updated=d+'T19:00', start='2026-12-05', reports={}, quotes={}, funds={},
                news={key:dict(source='巨潮',rows=[dict(day='2026-12-08',title='业绩预告')]*2)})
    file = tmp_path/'decision'/f'{d}.json'
    save(file,feed)
    data = {'market': {d: dict(rows={key:[0,0,8]})}}
    e, = dialogue._announcements(data,d,[])
    assert e['target']=='2026-12-14' and e['pct'] is None
    save(file,dict(feed,updated='2026-12-15T19:00',news={}))
    data['market']['2026-12-14'] = dict(rows={key:[0,0,-1]},quote='腾讯')
    e, = dialogue._announcements(data,'2026-12-14',[])
    assert (e['seen'],e['pct'],e['archive']) == (d+' 19:00',-1,'问答同日留档')


def test_blind_does_not_score_early_or_include_unsubmitted_packets(tmp_path,monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path)
    path = tmp_path/'research/model-lab/latest.json'
    a = dict(role='analyst',reviewer='甲',evidence='观察',risk='反例',invalidate='失效',p_net_positive=.42)
    case = dict(code='sh600001',date='2026-12-11',horizon=1,net_pct=-1.5,
                answers=[a,dict(a,role='challenge',reviewer='乙',p_net_positive=None)])
    stage = dict(checks=[case],summary='回顾',packets='未提交内容')
    save(path,dict(day='2026-12-14',stages={'7':stage}))
    assert not dialogue.blind('2026-12-11')['rows']
    r, = dialogue.blind('2026-12-14')['rows']
    assert r['target']=='2026-12-15' and r['net'] is None and not r['verdict']
    save(path,dict(day='2026-12-15',stages={'7':stage}))
    r, = dialogue.blind('2026-12-15')['rows']
    assert r['net']==-1.5 and '1/1' in r['verdict'] and '反方' in r['views'][1]
    assert '未提交内容' not in str(r)
    assert dialogue._due('2026-12-31',1) == '2027-01-04'
    assert dialogue._due('2027-12-31',1) is None
