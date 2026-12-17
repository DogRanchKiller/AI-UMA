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
import shutil
import subprocess
import sys

import requests
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parent
STATE = ROOT/'state'
DATA = STATE/'data'
WX = Path.home()/'.ashare-wechat'
BJ = timezone(timedelta(hours=8))
URL = 'https://dogranchkiller.github.io/ashare-live/preopen.html#'
sys.path[:0] = [str(ROOT/'app'), str(WX)]
from ashare import ai_relay, exchange_calendar as calendar
import wechat_hk as wx


def now():
    return datetime.now(BJ)


def read(path):
    return json.loads(path.read_bytes())


def dump(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(path)


def run_module(*args):
    env = dict(os.environ, ASHARE_HOME=str(STATE), TZ='Asia/Shanghai', OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1')
    if (STATE/'publish_enabled').exists():
        raise RuntimeError('publish_enabled')
    subprocess.run([ROOT/'venv/bin/python','-B','-X','utf8','-m',*args], cwd=ROOT/'app',
                   env=env, check=True, timeout=3000)


def collect(job, today):
    if today == date(2026,12,18):
        # 当天已在运行的试跑负责采集，复用封存资料，避免重复请求。
        if job != 'sync':
            return
        source = Path.home()/'ashare-accept-1215/ashare-20261216-224020-810423/state/data'
        for name in ['daily','decision','themes']:
            shutil.copytree(source/name, DATA/name, dirs_exist_ok=True)
        for name in ['bars.csv.gz','picks.csv','track.csv','info.csv']:
            shutil.copy2(source/name, DATA/name)
        run_module('ashare.trend_research')
    elif job == 'feed':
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


def analyse(packet):
    answer = ai_relay.ask(PROMPT, packet, timeout=210)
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
        rows.insert(1,['价格复核',label+f"。模拟复核区间 {s['low']:.2f}–{s['high']:.2f} 元。"])
        flows = [x.replace('同源下午','午后净额').replace('主力 ','主力净额 ') for x in s['evidence'] if x.startswith(('主力 ','同源下午 '))]
        if flows:
            rows.insert(2,['昨日资金','，'.join(flows)+'。'])
    rows.append(['市场背景',packet['market']+f"。共复核 {packet['screened']} 只候选。未含今日竞价，A 股当日买入次日才可卖出。"])
    return [packet['day'],packet['source'],rows]


def link(report, material):
    header, key = material[:20], material[20:]
    iv = os.urandom(12)
    data = gzip.compress(json.dumps(report,ensure_ascii=False,separators=(',',':')).encode())
    body = AESGCM(key).encrypt(iv,data,header)
    url = URL+base64.urlsafe_b64encode(header+iv+body).decode().rstrip('=')
    if len(url)>2000:
        raise ValueError('oversize')
    return url


def recorded(receipt):
    if not receipt.exists():
        return False
    state = read(receipt)
    if state['status']=='accepted':
        print('already_recorded','accepted')
        return True
    raise RuntimeError(f"微信回执待核 {state['status']} errcode={state.get('errcode')}，保留原件")


def send(today, text, url, *, retry=False):
    key = today.strftime('%Y%m%d')
    receipt = WX/f'analysis-{key}-preopen.json'
    if not retry and recorded(receipt):
        return
    token, user, template = wx.authorize(wx.unlock())
    payload = dict(touser=user,template_id=template,client_msg_id=f'ai-preopen-{key}-once',
                   data={'notice':{'value':text}})
    if url:
        payload['url'] = url
    clock = now()
    if clock.date()!=today or not '08:45'<=clock.strftime('%H:%M')<'09:25':
        raise ValueError('outside_window')
    record = dict(time=clock.isoformat(),status='attempt',length=len(url),sha256=hashlib.sha256(url.encode()).hexdigest(),retry=retry)
    if retry:
        prior=read(receipt)
        if (prior['status']!='rejected' or prior.get('retry') or prior.get('errcode') not in (-1,40001,40014,42001)
                or prior['sha256']!=record['sha256']):
            raise ValueError('不满足微信重试条件')
        record['previous']=prior
        dump(receipt,record)
    else:
        with receipt.open('x') as f:
            json.dump(record,f)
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
    accepted=result.ok and type(code) is int and code==0 and bool(reply.get('msgid'))
    record.update(status='accepted' if accepted else 'rejected' if code else 'unknown',
                  http=result.status_code,errcode=code if type(code) is int else None,finish=now().isoformat())
    dump(receipt,record)
    print(record)
    if not retry and record['status']=='rejected' and record['errcode'] in (-1,40001,40014,42001):
        return send(today,text,url,retry=True)
    if not accepted:
        raise RuntimeError(f"微信未确认受理 {record['status']} errcode={record['errcode']}")


def main(job, deliver=None):
    clock = now()
    today = clock.date()
    if calendar.is_session(today) is not True:
        print('closed_or_unverified',today)
        return
    if job in ('midday','close','feed','sync'):
        return collect(job,today)
    if job not in ('preview','morning'):
        raise ValueError('job')
    if job=='morning':
        receipt=WX/f'analysis-{today:%Y%m%d}-preopen.json'
        if recorded(receipt):
            return
        if not '08:45'<=clock.strftime('%H:%M')<'09:25':
            raise ValueError('outside_window')
    stage='资料待核，今日先观望'
    try:
        packet=inputs(today)
        stage='AI未完成，今日先观望'
        report=analyse(packet)
        dump(ROOT/'reports'/f'{today}-{job}.json',report)
        stage='简报加密失败，请稍后查看'
        url=link(report,(ROOT/'reader.bin').read_bytes())
        print(today,job,packet['source'],packet['screened'],len(packet['candidates']),len(url))
        text=f'{today:%m/%d}盘前·点开看全文'
    except Exception as exc:
        print(stage,type(exc).__name__)
        if job=='preview':
            raise
        text,url=stage,''
    if job=='morning':
        (deliver or send)(today,text,url)


if __name__=='__main__':
    os.umask(0o077)
    with (ROOT/'job.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:
            main(sys.argv[1])
        except Exception as exc:
            print(now().isoformat(),sys.argv[1],type(exc).__name__)
            raise SystemExit(1) from None
