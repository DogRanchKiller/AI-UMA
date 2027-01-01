"""香港盘前简报。系统 Python 负责微信和加密，行情沿用项目 venv。"""
import base64
import csv
from datetime import date, datetime, timedelta, timezone
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import requests

ROOT = Path(__file__).resolve().parent
STATE = ROOT/'state'
DATA = STATE/'data'
WX = Path.home()/'.ashare-wechat'
BJ = timezone(timedelta(hours=8))
URL = 'https://dogranchkiller.github.io/ashare-live/preopen.html#'
sys.path[:0] = [str(ROOT/'app'), str(WX)]
from ashare import ai_relay, evo_store, exchange_calendar as calendar
import wechat_hk as wx


def now():
    return datetime.now(BJ)


def read(path):
    return json.loads(path.read_bytes())


def dump(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)


def run_module(*args):
    env = dict(os.environ, ASHARE_HOME=str(STATE), TZ='Asia/Shanghai', OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1')
    if (STATE/'publish_enabled').exists():
        raise RuntimeError('publish_enabled')
    subprocess.run([ROOT/'venv/bin/python','-B','-X','utf8','-m',*args], cwd=ROOT/'app',
                   env=env, check=True, timeout=3000)


def collect(job, today):
    if job == 'feed':
        run_module('ashare.decision_feed')
    elif job in ('midday','close'):
        run_module('ashare',job)


def inputs(today):
    day = today.isoformat()
    plan = read(DATA/'decision/D1/plans'/f'{day}.json')
    source = plan['day']
    sealed = datetime.fromisoformat(plan['sealed']).astimezone(BJ)
    if (plan['target'] != day or calendar.next_session(date.fromisoformat(source)) != today
            or sealed.date().isoformat() != source or sealed.hour < 15 or sealed > now()):
        raise ValueError('stale_plan')
    folder = DATA/'daily'/source
    summary = read(folder/'summary.json')
    if summary['day'] != source or summary.get('partial_snapshot') or (folder/'rebuild_snapshot.pending').exists():
        raise ValueError('incomplete_market')
    page = (STATE/'复盘/趋势研究.html').read_text().split('id="research">',1)[1].split('</script>',1)[0]
    view = json.loads(page)
    if view['day'] != source or view['sealed'] != plan['sealed']:
        raise ValueError('stale_research')
    with (folder/'market.csv').open(encoding='utf-8-sig') as f:
        prices = {r['code']:r for r in csv.DictReader(f) if r['trade_date']==source}
    candidates = []
    for r in plan['rows']:
        c = r['code']
        if r['action'] != '建仓' or c not in view['candidates']:
            continue
        s = view['stocks'][c]
        if (s['name'] != r['name'] or s['stage']=='待核' or not re.fullmatch(r'(?:sh60[0135]|sz00[0123])\d{3}',c)
                or 'ST' in s['name'].upper() or '退' in s['name'] or prices[c]['name'] != s['name']
                or round(float(prices[c]['close'])*100) != r['close'] or round(s['close']*100) != r['close']):
            raise ValueError('quote_mismatch')
        company = view['company'].get(c,{})
        candidates.append(dict(code=c[2:], name=s['name'], close=s['close'], level=s.get('level'),
            trend=s['summary'], sector=s['sector'], high=r['high']/100, low=r['low']/100,
            evidence=r['why'], risks=r['caution']+company.get('risks',[]),
            events=[a['title'] for a in company.get('events',[])[:3]], missing=company.get('missing',[])[:3]))
    return dict(day=day, source=source, market=plan['market']['label']+'。'+plan['market']['note'],
                screened=len(plan['rows']), candidates=candidates)


PROMPT = '''为本人写中文盘前简报。只使用数据包的已封存公开市场证据。未开盘，无今日竞价、实时资金和隔夜更新。候选仅是模拟筛选，允许全否决。给出观察或等待的判断、关键依据及反证，写清可观察的确认和放弃条件。不得虚构数字、订单或实时信息，不预测收益，不给仓位。high、low 是模拟复核范围，level 是前期平台，区别盘中触碰与收盘失守。只选最值得复核的一只，证据不足就观望。返回 JSON 对象，code 为候选六位代码，观望则空字符串；summary 为今日判断，why 为具体原因，confirm 为开盘确认，cancel 为放弃条件，risk 为风险和证据局限。各项一句中文，分别不超过50字。无候选时也给出市场观察和等待的依据。'''


def close_record(data, today, *, previous):
    source = today
    if previous:
        source -= timedelta(days=1)
        while calendar.is_session(source) is False:
            source -= timedelta(days=1)
    if calendar.is_session(source) is True:
        for path in sorted((data/'ai-runs'/str(source)).glob('close-*.json'),reverse=True):
            record = read(path)
            if (record['prospective'] is True and record['packet']['date']==str(source)
                    and record['answer']['date']==str(source)):
                return record
    raise ValueError('missing_close_analysis')


def market_inputs(today):
    close = close_record(DATA,today,previous=True)['packet']
    day, source = str(today), close['date']
    packet = dict(day=day,source=source,market=close['facts'],screened=None,candidates=[])
    if not any((DATA/'scout'/source).glob('*/scan.json')):
        return packet
    # 发送进程是系统 Python。市场核验复用行情虚拟环境的 pandas 和封存读取器。
    raw = subprocess.check_output([ROOT/'venv/bin/python','-B','-X','utf8','-c',
        'import sys,json; from ashare.scout_archive import preopen_observations; '
        'print(json.dumps(preopen_observations(*sys.argv[1:])))',source,day],
        cwd=ROOT/'app',env=dict(os.environ,ASHARE_HOME=str(STATE)),timeout=60)
    rows = json.loads(raw)
    if rows:
        packet.update(candidates=rows,screened=len(rows),independent=True)
    return packet


def analyse(packet):
    if not (STATE/'relay_enabled').is_file():
        raise ValueError('盘前未启用外部模型')
    independent = packet.get('independent')
    prompt = PROMPT + ('本批仅供独立市场观察，未取得个人或正式推荐资格。low、high 仅为价格观察范围。' if independent else '')
    answer = ai_relay.ask(prompt, packet, timeout=210)
    choices = {s['code']:s for s in packet['candidates']}
    code = answer['code']
    if not isinstance(code,str) or (code and code not in choices):
        raise ValueError('unknown_code')
    rows = []
    for k, title in [('summary','今日判断'),('why','主要依据'),('confirm','开盘确认'),('cancel','放弃条件'),('risk','风险与局限')]:
        text = answer[k]
        if not isinstance(text,str) or not text.strip() or len(text)>100 or '://' in text:
            raise ValueError('invalid_analysis')
        rows.append([title,text.strip()])
    if code:
        s = choices[code]
        rows[0][0] = f"{s['name']} · {code}"
        label = f"昨收 {s['close']:.2f} 元"
        if s['level']:
            label += f"，原平台 {s['level']:.2f} 元"
        interval = '观察区间' if independent else '模拟复核区间'
        rows.insert(1,['价格复核',label+f"。{interval} {s['low']:.2f}–{s['high']:.2f} 元。"])
        flows = [x.replace('同源下午','午后净额').replace('主力 ','主力净额 ') for x in s['evidence'] if x.startswith(('主力 ','同源下午 '))]
        if flows:
            rows.insert(2,['昨日资金','，'.join(flows)+'。'])
    scope = '缺当日 D1 预案，仅复核上日市场统计' if packet['screened'] is None else f"共复核 {packet['screened']} 只候选"
    if independent:
        scope = f"独立扫描复核 {packet['screened']} 只，仅作市场观察，个人资格待核"
    rows.append(['市场背景',packet['market']+f'。{scope}。未含今日竞价，A 股当日买入次日才可卖出。'])
    return [packet['day'],packet['source'],rows]


def link(report, material):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    header, key = material[:20], material[20:]
    iv = os.urandom(12)
    data = gzip.compress(json.dumps(report,ensure_ascii=False,separators=(',',':')).encode())
    body = AESGCM(key).encrypt(iv,data,header)
    url = URL+base64.urlsafe_b64encode(header+iv+body).decode().rstrip('=')
    if len(url)>2000:
        raise ValueError('oversize')
    return url


def recorded(receipt, *, retry_window=None):
    if not receipt.exists():
        return False
    try:
        state = read(receipt)
        if not isinstance(state,dict) or not isinstance(state.get('status'),str) or not isinstance(state.get('window',''),str):
            raise ValueError
    except (OSError, ValueError):
        raise ValueError('微信回执损坏或无法读取，提交结果未知，保留原件待核，禁止重发') from None
    if state['status']=='accepted':
        print('already_recorded','accepted')
        return True
    if retry_window and state['status'] in ('authorizing','blocked','rejected'):
        if state.get('window','') >= retry_window:
            raise RuntimeError(f'微信 {retry_window} 已补发，保留原件')
        return False
    raise RuntimeError(f"微信回执待核 {state['status']} errcode={state.get('errcode')}，保留原件")


def deliver_notice(receipt, message_id, text, url, allowed, *, retry_rejection=False, retry_window=None):
    temporary = (-1,40001,40014,42001)
    if recorded(receipt, retry_window=retry_window):
        return
    previous = read(receipt) if retry_window and receipt.exists() else None
    if previous and previous['status']=='rejected' and previous.get('errcode') not in temporary:
        raise RuntimeError(f"微信拒绝不补发 errcode={previous.get('errcode')}，保留原件")
    if not allowed(now()):
        raise ValueError('outside_window')
    if not text or len(text)>20 or not text.isprintable() or '://' in text:
        raise ValueError('invalid_notice')
    record = dict(time=now().isoformat(), status='authorizing', length=len(url),
                  sha256=hashlib.sha256(url.encode()).hexdigest(), retry=previous is not None)
    if retry_window:
        record['window'] = retry_window
    if previous is None:
        evo_store.seal(receipt,record)
    else:
        record['previous'] = previous
        dump(receipt,record)
    while True:
        try:
            token, user, template = wx.authorize(wx.unlock())
            clock = now()
            if not allowed(clock):
                raise ValueError('outside_window')
        except (Exception, SystemExit) as exc:
            record.update(status='blocked',error=type(exc).__name__,finish=now().isoformat())
            dump(receipt,record)
            raise RuntimeError('微信发送前检查失败，未提交') from None
        payload = dict(touser=user,template_id=template,client_msg_id=message_id,
                       data={'notice':{'value':text}})
        if url:
            payload['url'] = url
        record.update(time=clock.isoformat(),status='attempt',
                      message_sha256=hashlib.sha256(message_id.encode()).hexdigest())
        dump(receipt,record)
        submit(receipt,record,token,payload)
        if record['status']=='accepted':
            return
        if (retry_rejection and not retry_window and not record['retry'] and record['status']=='rejected'
                and record['errcode'] in temporary and allowed(now())):
            record = dict(time=now().isoformat(),status='authorizing',length=len(url),
                          sha256=record['sha256'],retry=True,previous=record)
            continue
        raise RuntimeError(f"微信未确认受理 {record['status']} errcode={record['errcode']}")


def submit(receipt, record, token, payload):
    try:
        with requests.Session() as session:
            session.trust_env=False
            result=session.post(wx.API+'message/template/send',params={'access_token':token},json=payload,timeout=(5,12),allow_redirects=False)
            reply=result.json()
            if not isinstance(reply,dict):
                raise ValueError('微信回包格式不符')
    except (requests.RequestException,ValueError) as exc:
        record.update(status='unknown',error=type(exc).__name__,finish=now().isoformat())
        dump(receipt,record)
        raise RuntimeError('微信发送结果未知，待核对实收') from None
    code=reply.get('errcode')
    msgid=reply.get('msgid')
    valid_id=(type(msgid) is int and msgid>0) or (isinstance(msgid,str) and bool(msgid.strip()))
    status='unknown'
    if result.status_code==200 and type(code) is int:
        if code==0 and valid_id:
            status='accepted'
        elif code and msgid is None:
            status='rejected'
    record.update(status=status,has_msgid=valid_id,
                  http=result.status_code,errcode=code if type(code) is int else None,finish=now().isoformat())
    dump(receipt,record)
    print(status,record['finish'],record['http'],record['errcode'],'link',bool(record['length']))


def independent_notify():
    return all((STATE/f'{flag}_enabled').is_file() for flag in
               ('formal','private_jobs','core_only','independent','notify','preopen_notify'))


def send(today, text, url):
    if not (STATE/'notify_enabled').is_file():
        raise ValueError('盘前未启用通知')
    key = today.strftime('%Y%m%d')
    if url and not (len(url)<=2000 and (
            re.fullmatch(re.escape(URL)+r'[A-Za-z0-9_-]{70,}',url) or
            re.fullmatch(r'https://dogranchkiller\.github\.io/ashare-live/b'+key+r'\.html\?v=[0-9a-f]{10}',url))):
        raise ValueError('invalid_brief_link')
    def allowed(clock):
        return (clock.date()==today and '08:45'<=clock.strftime('%H:%M')<'09:25'
                and (STATE/'notify_enabled').is_file()
                and (os.environ.get('UMA_SCHEDULE') != 'independent' or independent_notify()))
    deliver_notice(WX/f'analysis-{key}-preopen.json',f'ai-preopen-{key}-once',text,url,
                   allowed,retry_rejection=True)


def self_test_once():
    deliver_notice(WX/'self-test-once.json','uma-self-test-once','本人测试·请核对锁屏提醒','',lambda clock: True)


def independent_morning(clock, *, deliver):
    today = clock.date()
    if calendar.is_session(today) is not True or clock.strftime('%H:%M') != '08:45':
        return
    folder = DATA/'automation'/str(today)
    folder.mkdir(parents=True, exist_ok=True)
    receipt = folder/'0845-preopen.json'
    # 主线没有趋势页更新。仅核上个交易日事前收盘记录，不重跑研究，也不补 D1。
    if receipt.exists():
        return
    source, rows = None, []
    try:
        record = close_record(DATA,today,previous=True)
        source = record['packet']['date']
        answer = record['answer']
        rows = [['上日收盘',answer['summary'].strip()],['主要依据',record['packet']['facts'].strip()],
                ['局限',answer['counter'].strip()],['今日待核',answer['verify'].strip()]]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    ready = bool(rows) and all(text for _,text in rows)
    dump(receipt,dict(day=str(today),at=clock.isoformat(),source=source,ready=ready))
    if not ready:
        raise ValueError('上个交易日收盘分析待核')
    # 统一版只在 08:30 投递。即便早档结果未知，08:45 也只留核验记录。
    if (STATE/'unified_enabled').is_file() or (WX/f'analysis-{today:%Y%m%d}-wealth-0830.json').exists():
        return
    if not independent_notify() or now().date()!=today or recorded(WX/f'analysis-{today:%Y%m%d}-preopen.json'):
        return
    rows.append(['时效',f'复用 {source} 收盘分析，未含隔夜、今日竞价或盘中信息。'])
    report = [str(today),source,rows]
    dump(ROOT/'reports'/f'{today}-morning.json',report)
    deliver(today,f'{today:%m/%d}盘前·上日收盘回看',link(report,(ROOT/'reader.bin').read_bytes()))


def main(job, deliver=None):
    clock = now()
    today = clock.date()
    if calendar.is_session(today) is not True:
        print('closed_or_unverified',today)
        return
    if job in ('midday','close','feed'):
        return collect(job,today)
    if job not in ('preview','morning'):
        raise ValueError('job')
    if job=='morning':
        if not (STATE/'notify_enabled').is_file():
            raise ValueError('盘前未启用通知')
        receipt=WX/f'analysis-{today:%Y%m%d}-preopen.json'
        if recorded(receipt):
            return
        if not '08:45'<=clock.strftime('%H:%M')<'09:25':
            raise ValueError('outside_window')
    stage='盘前资料待核，暂无全文'
    try:
        plan=DATA/'decision/D1/plans'/f'{today}.json'
        if plan.exists() or (STATE/'relay_enabled').is_file():
            if plan.exists():
                packet=inputs(today)
            else:
                packet=market_inputs(today)
            stage='盘前分析未完成，暂无全文'
            report=analyse(packet)
            title='盘前'
        else:
            from ashare import forward_brief
            report=forward_brief.render(DATA,today)
            title='盘前研究'
        stage='盘前全文保存失败'
        dump(ROOT/'reports'/f'{today}-{job}.json',report)
        stage='盘前全文链接生成失败'
        url=link(report,(ROOT/'reader.bin').read_bytes())
        print(today,job,title,report[1],len(url))
        text=f'{today:%m/%d}{title}·点开看全文'
    except Exception as exc:
        print(stage,type(exc).__name__)
        if job=='preview':
            raise
        text,url=stage,''
    if job=='morning':
        (deliver or send)(today,text,url)


if __name__=='__main__':
    os.umask(0o077)
    if sys.argv[1:]==['self-test-once']:
        try:
            self_test_once()
        except Exception as exc:
            raise SystemExit('self_test_failed_'+type(exc).__name__) from None
        sys.exit(0)
    with (ROOT/'job.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:
            main(sys.argv[1])
        except Exception as exc:
            print(now().isoformat(),sys.argv[1],type(exc).__name__)
            raise SystemExit(1) from None
