"""微信与私人消息中心共用当时的决策快照。仅加密正文包含模拟明细。"""
from datetime import datetime, timedelta
from hashlib import sha256
import json

from . import close_proof, evo_store, exchange_calendar, session_review


SLOTS = {'0830':'盘前','0929':'竞价','1135':'午间','1430':'尾盘','1630':'收盘','2200':'次日计划'}


def channel_state(receipt, message_id, now, *, notice_at=None):
    """只给出查看时已经可见、且属于这条消息的渠道证据。"""
    from .ai_million import delivery_state
    if not receipt or receipt.get('status') in ('authorizing','blocked'):
        return delivery_state(receipt), {}
    try:
        start = datetime.fromisoformat(receipt['time'])
        if (not start.tzinfo or start > now or notice_at and start < notice_at
                or receipt.get('message_sha256') != sha256(message_id.encode()).hexdigest()):
            return '结果未知', {}
    except (KeyError, ValueError, TypeError):
        return '结果未知', {}
    submitted = dict(time=receipt['time'],status='attempt')
    try:
        finish = datetime.fromisoformat(receipt['finish'])
        if not start <= finish <= now:
            return '结果未知', submitted
    except (KeyError, ValueError, TypeError):
        return '结果未知', submitted
    if receipt.get('status')=='rejected' and not (receipt.get('http')==200
            and type(receipt.get('errcode')) is int and receipt['errcode'] and receipt.get('has_msgid') is False):
        return '结果未知', submitted
    return delivery_state(receipt,message_id), receipt


def confirmation(data, receipt, now):
    """按原始回执摘要匹配本人单独确认的时间，渠道受理和网页访问均不代签。"""
    if receipt.get('status') not in ('attempt','unknown','accepted') or not receipt.get('sha256'):
        return None,None
    try:
        start = datetime.fromisoformat(receipt['time'])
        path = data/'session-review'/str(start.date())/'confirmed'/f'{evo_store.digest(receipt)}.json'
        if not path.is_file():
            return None,None
        proof = json.loads(path.read_bytes())
        received = proof.get('received')
        when = datetime.fromisoformat(received)
        if proof.get('source')!='本人微信确认' or not start<=when<=now:
            return None,None
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return None,None
    try:
        read = proof.get('read')
        return received,read if when<=datetime.fromisoformat(read)<=now else None
    except (ValueError, TypeError):
        return received,None


def _failure_report(data, clock, reason=None):
    day = str(clock.date())
    target = exchange_calendar.next_session(clock.date())
    status = reason or close_proof.study_failure(data,day,clock)
    version = evo_store.digest([day,str(target),status])
    rows = [['研究待核',f'{target or "下个交易日"} · {status} · 版 {version[:10]}'],
            ['影响','未形成可核的次日预案，不计作主动空仓，不能据此模拟成交。'],
            ['下一步','盘前核对当晚资料版本和模型回执，未核实前仅观察。']]
    return version, [day,day,rows]


def _next_plan(data, clock):
    day = str(clock.date())
    target = exchange_calendar.next_session(clock.date())
    if not target:
        raise ValueError('下个交易日待核')
    file = data/'ai_million/research'/f'{target}.json'
    unified = (data.parent/'unified_enabled').is_file()
    if unified and not file.is_file():
        return _failure_report(data,clock)
    record = json.loads(file.read_bytes())
    if unified:
        scan = close_proof.final_scan(data,day,clock)
        if scan['finance_version'] != record.get('study',{}).get('version'):
            raise ValueError('次日计划与末次补数版本不符')
        if (record.get('day')==day and record.get('target')==str(target) and record.get('model')!='隔离验证'
                and record.get('status') in ('缺答降级','研究失败','请求结果待核')
                and datetime.fromisoformat(scan['at'])<=datetime.fromisoformat(record['at'])<=clock):
            return _failure_report(data,clock,record['status'])
        if datetime.fromisoformat(scan['at']) > datetime.fromisoformat(record['reviewed_at']):
            raise ValueError('次日计划与末次补数版本不符')
    if (record['day']!=day or record['target']!=str(target) or record['model']=='隔离验证'
            or record['status'] not in ('已有预案','主动空仓','缺资料','无合适机会')
            or not day == record['reviewed_at'][:10] == record['finished_at'][:10]
            or not datetime.fromisoformat(record['reviewed_at'])<=datetime.fromisoformat(record['finished_at'])<=clock):
        raise ValueError('次日研究版本待核')
    decision = record['packet'].get('decision',{})
    version = decision.get('id') or evo_store.digest(record)
    plans = [r['plan'] for r in record['reports']]
    if bool(plans)!=(record['status']=='已有预案'):
        raise ValueError('次日预案状态不符')
    audit = ''
    if unified:
        audit, reports = close_proof.reviewed_reports(data,record)
        plans = [r['plan'] for r in reports]
    watch = []
    for p in plans[:3]:
        watch.append(f"{p['code']} {p['action']}复核区间 {p['low']/100:.2f}–{p['high']/100:.2f} 元，"
                     f"至 {p['until'][11:16]}。失效条件：{p['invalidation'][:55]}")
    status = '研究待核' if audit and record['status']!='缺资料' else record['status']
    if audit and plans:
        status = '仅保留原持仓复评'
    rows = [['次日计划',f"{target} · {status} · 共 {len(plans)} 项 · 版 {version[:10]}"],
            ['研究依据',record['reason'][:150]],['关注条件','\n'.join(watch) or '暂无操作预案，盘前重新核实'],
            ['有效期',f'{target} 当日按各项时限复核。公告、报价或资金变化后重评，未触发不执行。']]
    if audit or record['status']=='缺资料':
        rows[0][1] += ' · '+(audit or '资料待补')
        if audit:
            rows[1][1] = audit
        if not plans:
            rows[2][1] = '仅观察，不据此模拟成交。盘前重新核对资料和独立审核回执。'
            rows[3][1] = '本档没有可执行的正式计划。'
    return version, [day,day,rows]


def scheduled(data, clock):
    day, slot = str(clock.date()), clock.strftime('%H%M')
    if slot=='2200':
        return _next_plan(data,clock)
    review = session_review.latest(data, clock)
    start = {'0830':'08:00','0929':'09:26','1135':'11:30','1430':'14:25','1630':'15:00'}[slot]
    if not review or review['at'][11:16]<start:
        raise ValueError('缺当档决策')
    version = review['id']
    hm = review['at'][11:16]
    ranked = review['ranked']
    first = next((r for r in ranked if r['code']==review.get('first')), {})
    focus = '、'.join((r.get('name') or r['code']) for r in ranked[:3]) or '暂无首选'
    summary = f"{hm} 版 {version[:10]} · {review['plan']} · "
    summary += ('首选 '+(first.get('name') or first['code']) if first else '暂无首选')
    if ranked:
        summary += ' · 观察 '+focus
    change = review.get('change')
    changed = (f"{change['at']} 从 {change['previous'] or '空缺'} 到 {change['current'] or '空缺'}，{change['reason']}"
               if change else '首选未变')
    reasons = first.get('reason') or review.get('reason') or review['research']
    invalid = first.get('invalidation') or '待新证据和有效报价，暂不执行'
    gaps = '、'.join(dict.fromkeys(review['gaps']))[:90]
    if slot=='0929':
        return version, [day,day+' '+hm,[['竞价复核',summary],['首选变化',changed],['观察依据',reasons[:120]],
                                         ['失效条件',f"{invalid[:100]}。{gaps}。开盘后按新报价复核。"]]]
    held = '、'.join(f"{c} {r['action']}" + (f"（{r['issues'][0]}）" if r['issues'] else '')
                    for c,r in list(review['holdings'].items())[:5]) or '暂无记录'
    sectors = '、'.join(f"{s['industry']} {s['net']/10000:+.0f} 万" for s in review['sectors'][:3]) or '待核'
    stamp = {'0830':review['prior'],'1135':day+' 11:30','1430':day+' '+hm,'1630':day}[slot]
    title = {'0830':'上日收盘','1630':'收盘统计'}.get(slot,'样本变化')
    summary += f"。模拟持仓{held}。" if not review['holdings'] else f"。模拟持仓：{held}。"
    if slot=='0830':
        summary += '隔夜复核：'+(review.get('reason') or review['research'])[:90]
    else:
        summary += f"行情覆盖 {review['covered']}/{review['universe']} 只。行业样本净额：{sectors}。{changed}"
    if slot=='1630':
        book = data/'ai_million/account.json'
        days = json.loads(book.read_bytes())['days'] if book.is_file() else []
        last = days[-1] if days else {}
        if last.get('day')==day and not last.get('pending') and last.get('pnl') is not None and last.get('equity') is not None:
            summary += f"。模拟当日盈亏 {last['pnl']/100:+.2f} 元"
        else:
            summary += '。模拟日结待核'
    next_check = {'0830':'竞价后核对','1135':'午后重评','1430':'收盘前核对隔夜风险','1630':'当日已结束，晚间复核次日计划'}[slot]
    return version, [day,stamp,[[title,summary],['AI 观察',reasons[:130]],['局限',gaps or '仅限本档可核样本'],
                                ['待核对',f'{next_check}。失效条件：{invalid[:100]}']]]


def trade_report(session, plan, review, qty):
    quote = datetime.fromisoformat(review['quote_at'])
    end = min(datetime.fromisoformat(plan['until']),quote+timedelta(seconds=plan['max_age']))
    if plan['action'] in ('减仓','清仓','卖出'):
        end = min(end,quote.replace(second=0,microsecond=0)+timedelta(minutes=1))
    return [session['day'],quote.strftime('%H:%M:%S'),[
        ['百万模拟',f"{plan['code']} · 计划{plan['action']} {qty} 股，成交待核"],
        ['触发依据',plan['reason'][:150]],
        ['执行条件',f"报价 {review['price_fen']/100:.2f} 元，复核区间 {plan['low']/100:.2f}–{plan['high']/100:.2f} 元。{plan['check'][:80]}"],
        ['失效条件',plan['invalidation'][:120]],
        ['有效期',f"本次报价最迟 {end:%H:%M:%S} 失效，原预案至 {plan['until'][11:16]}。过期需重评。"],
        ['决策版本',f"{session['at'][11:16]} 版 {session['id'][:10]} · 预案 {plan['message_id'][:10]}"]]]


def send(pre, data, clock, key, title, version, report, allowed):
    receipt = pre.WX/f'analysis-{key}.json'
    if pre.recorded(receipt):
        return
    url = pre.link(report,(pre.ROOT/'reader.bin').read_bytes()) if report else ''
    if report:
        pre.dump(pre.ROOT/'reports'/f'{clock.date()}-{key[9:]}.json',report)
    text = f'{clock:%m/%d}{title}·点开核对详情' if report else f'{title}·本档资料待核'
    if report and report[2][0][0]=='研究待核':
        text = f'{clock:%m/%d}研究待核·点开查看原因'
    try:
        pre.deliver_notice(receipt,'ai-'+key,text,url,allowed)
    finally:
        if receipt.is_file():
            raw = pre.read(receipt)
            entry = dict(at=clock.isoformat(),title=title,version=version,report=report,receipt=raw)
            evo_store.seal(data/'session-review'/str(clock.date())/'notices'/f'{key}.json',entry)


def risk(pre, data, review):
    clock = datetime.fromisoformat(review['at'])
    if not ('09:30'<=review['at'][11:16]<'11:30' or '13:00'<=review['at'][11:16]<'15:00'):
        return
    previous = session_review.latest(data, clock.replace(second=0,microsecond=0)-timedelta(seconds=1))
    events = []
    for code in dict.fromkeys([*review['holdings'],*review['blocked']]):
        row = review['watch'][code]
        prior = previous.get('watch',{}).get(code,{})
        for issue in row['issues']:
            if issue=='新公告待核原文':
                if len(row['notices'])<=len(prior.get('notices',[])):
                    continue
            elif issue not in ('资金由正转负','已错过，等待重新确认','低于观察区间') or issue in prior.get('issues',[]):
                continue
            events.append(f'{code} {issue}')
    if not events:
        return
    def allowed(at):
        return (at.isoformat()[:16]==review['at'][:16] and not (pre.WX/'trial-1217/confirmed').exists()
                and all((data.parent/f'{k}_enabled').is_file() for k in ('formal','private_jobs','independent','unified','notify','research_jobs')))
    if not allowed(pre.now()):
        return
    report = [review['day'],clock.strftime('%H:%M:%S'),[
        ['即时风险',f"{len(events)} 项变化 · 版 {review['id'][:10]}"],['复核原因','\n'.join(events[:10])],
        ['处理条件','暂停相关新增投入，复核公告、资金和报价。缺资料不触发卖出。'],['时效','仅限本分钟，下一版重评。']]]
    send(pre,data,clock,f'{clock:%Y%m%d}-risk-{clock:%H%M}','即时风险',review['id'],report,allowed)
