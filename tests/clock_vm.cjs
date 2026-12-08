const vm = require('node:vm');
const fs = require('node:fs');
const src = fs.readFileSync('page.js','utf8');
const day = '2026-12-07', fri = '2026-12-04';
const ms = (t,d=day) => Date.parse(d+'T'+t+'+08:00');
const flush = () => new Promise(r=>setImmediate(r));
function page(t) {
  let now = ms(t), flowDay=day, flowFail=false, requests=0;
  const els={}, listeners={};
  class Clock extends Date { constructor(...args){super(...(args.length?args:[now]))} static now(){return now} }
  const document={hidden:false,getElementById:id=>els[id]??=( {addEventListener:(ev,fn)=>listeners[id+ev]=fn} ),
    querySelectorAll:()=>[],addEventListener:(ev,fn)=>listeners[ev]=fn};
  async function fetch(url){
    requests++;
    if(url.includes('fflow')){
      if(flowFail)throw Error('offline');
      return {ok:true,json:async()=>({data:{klines:[`${flowDay} 09:31,2,0,0,1,1`]}})};
    }
    if(url.includes('Pool'))return {ok:true,json:async()=>({rc:0,data:{tc:0,pool:[],qdate:20261207}})};
    const v=Array(52).fill('0');
    Object.assign(v,{1:'A',2:'600001',3:'10',4:'10',5:'10',6:'1',30:'20261207093500'});
    return {ok:true,arrayBuffer:async()=>Buffer.from('v_sh600001="'+v.join('~')+'";')};
  }
  const ctx=vm.createContext({Date:Clock,document,fetch,window:{addEventListener:()=>{}},location:{hash:''},AbortController,
    TextDecoder,TextEncoder,setTimeout:()=>1,clearTimeout:()=>{},setInterval:()=>1,CFG:{online:false,main:[],back:10},LISTS:[]});
  const ev=s=>vm.runInContext(s,ctx);
  ev(src); ev(`render=statusBox; S.ready=true; S.data={day:'${fri}',lists:[{code:'sh600001',close:10}],days:[]};`);
  return {ev,els,listeners,document,time:(t,d)=>now=ms(t,d),advance:n=>now+=n,requests:()=>requests,
    flowDay:d=>flowDay=d, fail:b=>flowFail=b, now:()=>now};
}
(async()=>{
  const o={}, p=page('09:31:05');
  o.phases=['09:14','09:25','09:29','09:31','11:30','11:31','13:00','15:00','15:01','09:31'].map((t,i)=>{
    p.time(t, i===9?'2026-12-06':day); return p.ev('phase(bj(Date.now()))');});
  p.time('09:34:05');p.flowDay(fri);p.ev('refreshAll()');await flush();
  p.time('09:35:05');p.ev('tick()');await flush();
  o.lateSourceNext=new Date(p.ev('S.flow.next')+8*3600e3).toISOString().slice(0,19);
  p.flowDay(day);p.time('10:00:05');p.ev('tick()');await flush();o.flowDayAt10=p.ev('S.flow.day');
  const q=page('10:00:05');q.ev('refreshAll()');await flush();let count=q.requests();
  q.document.hidden=true;q.time('10:03:55');q.ev('tick()');await flush();o.hiddenRequests=q.requests()-count;
  q.document.hidden=false;q.listeners.visibilitychange();await flush();q.time('10:04:05');q.ev('tick()');await flush();
  o.wakeRequests=q.requests()-count;
  q.time('10:10:05');q.listeners.refreshclick();await flush();q.advance(119999);q.ev('lockButton()');o.buttonLocks=[q.els.refresh.disabled];
  q.advance(1);q.ev('lockButton()');o.buttonLocks.push(q.els.refresh.disabled);
  const r=page('10:00:05');r.fail(true);o.delays=[];
  for(let i=0;i<6;i++){await r.ev('run("flow")');const wait=r.ev('S.flow.next-Date.now()');o.delays.push(wait/60000);r.advance(wait);}
  r.fail(false);await r.ev('run("flow")');o.recovered=Array.from(r.ev('[S.flow.fails,S.flow.error]'));
  const s=page('15:01:05');s.ev('refreshAll()');await flush();s.time('16:31:05');s.ev('tick()');await flush();
  o.after1630=s.els['status-errs'].innerHTML; o.afterRender=s.ev('staleList()');
  console.log(JSON.stringify(o));
})().catch(e=>{ console.error(e);process.exitCode=1 });
