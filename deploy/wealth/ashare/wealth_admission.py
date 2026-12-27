"""逐方法复核。只读受信任的登记、审批和账本，保留风险信息，不写账户。"""
from datetime import datetime, timedelta, timezone
from unicodedata import normalize

from . import board, wealth_book, wealth_study, wealth_trial


# 具体品种需本人另行核准，研究登记、资料核验和方法批准均不扩充此名单。
PERSONAL_ETFS = frozenset()


def personal_main(code, name):
    return (isinstance(code, str) and code.isascii() and board.is_main(code) and isinstance(name, str)
            and board.tradable_name(normalize('NFKC', name)))


def personal_eligible(code, asset):
    if 'weights' in asset or asset.get('type', '').endswith('ETF'):
        return (code in PERSONAL_ETFS and asset.get('type') == '国内股票型ETF'
                and asset.get('verified') is True and bool(asset.get('weights')))
    return personal_main(code, asset.get('name'))


def strategy_grade(record, code, action, at, ledger):
    """仅消费内部封存的逐方法准入回执。模型给出的等级、命中数或模拟盈利不算批准。"""
    if not isinstance(record, dict):
        return None
    zone = timezone(timedelta(hours=8))
    try:
        stamps = [datetime.fromisoformat(t) for t in (record['at'], at, record['expires'])]
        checked, opened, expires = [t.astimezone(zone) if t.tzinfo else t.replace(tzinfo=zone) for t in stamps]
    except (KeyError, TypeError, ValueError):
        return None
    key = record.get('key')
    if (not isinstance(key, list) or len(key)!=4 or not all(key) or key[2:]!=['personal',code]
            or record.get('status')!='限定使用' or record.get('reasons')!=[] or not record.get('approval')
            or record.get('ledger')!=ledger or record.get('action')!=action
            or checked.date()!=opened.date() or not checked<=opened<expires
            or record.get('grade') not in ('偏弱','中性','有利') or type(record.get('budget')) is not int
            or record['budget']<=0 or type(record.get('qty')) is not int or record['qty']<=0):
        return None
    return record['grade']


def catalog():
    """登记范围与实际授权分开。待登记的观察方法没有可用操作。"""
    rules = []
    for name, asset, environment in [
            ('首板次开','主板非ST','首板后次日开盘'), ('限价时延','主板非ST','重点池11点复评'),
            ('行业连板领先','主板非ST','行业连板'), ('稳步上行','主板非ST','趋势延续'),
            ('资金活跃横盘','主板非ST','横盘'), ('回调资金回流','主板非ST','回调后回流'),
            ('放量突破','主板非ST','成交放大'), ('动态止盈','主板非ST','盈利持仓'),
            ('盈利加仓','主板非ST','盈利后再确认'), ('回调加仓','主板非ST','回调后再确认'),
            ('资金分歧','主板非ST','资金异源分歧'), ('历史身份复现','主板非ST','上市与退出时点可核'),
            ('红利切换','国内股票型ETF','上证红利对照'), ('宽基切换','国内股票型ETF','沪深300对照'),
            ('黄金替代现金','黄金ETF','股票单位相同'), ('债券研究','债券ETF','利率变化'),
            ('跨境研究','跨境ETF','汇率与交易日错位')]:
        rule = dict(method=name, version='观察稿', asset=asset, environments=[environment], minutes=0,
                    actions=[], protocol='待登记', budget=None, stops=['超限','数据退化','效果失稳','到期或撤销'])
        if name=='首板次开':
            rule.update(version='first-v1', protocol='method_study v1', stop='独立复算扣费后落后同日对照')
        elif name=='限价时延':
            # W08 仅尝试一组限价，但与首板同属两方法校正范围。
            rule.update(version='delay-cap-v1', protocol='short', attempts=2, minimum=1, minutes=15, actions=['首选'],
                        expiry='2026-12-18T09:30:00+08:00')
        elif asset=='国内股票型ETF':
            rule.update(codes=['sh510880' if name=='红利切换' else 'sh510300'])
        elif asset=='黄金ETF':
            rule.update(version='gold-cash-v1', protocol='同股票单位防守对照', codes=['sh518880'], actions=['首选'])
        rules.append(rule)
    return rules


def assess(rule, at, *, grant=None, checks=None, samples=(), batch=None, card=None, history=()):
    """每次复评绑定具体方法、版本、账户、标的及审批。history 为历次返回值。"""
    grant, checks, card = grant or {}, checks or {}, card or {}
    method, version = rule['method'], rule['version']
    account, code = card.get('account'), card.get('code')
    key = [method, version, account, code]
    previous = [r for r in history if r['key']==key]
    if previous and previous[-1]['at'] > at:
        raise ValueError('不能倒序复评')
    day = datetime.fromisoformat(at).date().isoformat()
    reasons = wealth_trial.prerequisites(batch or {}, day, book_checked=(
        card.get('reconciliation')=='已核对' and checks.get('fees') is True))
    for field, reason in [('registered','未完成登记'), ('history','历史复现待核'),
                          ('independent','独立验证待核'), ('simulation','时延及费用压力待核'),
                          ('stable','效果失稳或待核'), ('scope','品种身份或穿透待核'),
                          ('risk','风险参数或限额待核')]:
        if checks.get(field) is not True:
            reasons.append(reason)
    if (checks.get('key') != key or checks.get('ledger') != card.get('ledger') or checks.get('at') != at
            or checks.get('receipt') != (batch or {}).get('receipt')):
        reasons.append('复核与本次计划不匹配')
    forward = None
    if rule.get('protocol')=='short':
        if rule.get('expiry'):
            expiry = datetime.fromisoformat(rule['expiry'])
            now = datetime.fromisoformat(at)
            if (now if now.tzinfo else now.replace(tzinfo=expiry.tzinfo))>=expiry:
                reasons.append('试验已到期，后续仅跟踪')
        eligible = [r for r in samples if r['method']==method and r['version']==version and r['day']<day
                    and r.get('exit') and r['exit']<day]
        forward = wealth_study.review(eligible, rule['attempts'], rule['minimum'])
        if forward['status']!='待独立评审':
            reasons.append(forward['reason'])
    elif checks.get('protocol') != rule['protocol'] or checks.get('forward') is not True:
        reasons.append('原登记或独立期限前向记录待核')
    if rule.get('codes') is not None and code not in rule['codes']:
        reasons.append('超出登记品种')
    personal = account == 'personal'
    increasing = card.get('action') in ('首选', '分批建仓', '买入', '加仓')
    if personal and increasing:
        if rule['asset']=='主板非ST':
            if not personal_main(code, checks.get('name')):
                reasons.append('主板身份不符')
        elif (rule['asset']!='国内股票型ETF' or code not in PERSONAL_ETFS
              or checks.get('verified') is not True or card.get('after', {}).get('unknown')!=0):
            reasons.append('个人参与品种未核准')
        if card.get('risk_state', {}).get('paused'):
            reasons.append('本人已暂停新增风险')
        if card.get('risk_state', {}).get('history_gap') or card.get('gaps'):
            reasons.append('个人风险资料待核')
    elif not personal and rule['asset']=='主板非ST' and not (code and board.is_main(code) and board.tradable_name(checks.get('name',''))):
        reasons.append('主板身份不符')
    if rule['asset'] not in ('主板非ST','国内股票型ETF','黄金ETF'):
        reasons.append('保留研究')
    if rule['asset']=='黄金ETF' and grant.get('new_asset') is not True:
        reasons.append('黄金未单独批准')
    approval = grant.get('id')
    if not (approval and grant.get('confirmed') is True and grant.get('key')==key and account and code
            and grant.get('start','') and grant['start']<=at<grant.get('until','')
            and grant.get('parameters') and grant['parameters']==checks.get('parameters')):
        reasons.append('未获本账户、本版及参数的有效批准')
    if checks.get('environment') not in rule['environments'] or checks.get('environment') not in grant.get('environments',[]):
        reasons.append('适用环境待核')
    lag, cap = checks.get('minutes'), grant.get('budget')
    if type(lag) is not int or not 0<=lag<=min(rule['minutes'],grant.get('minutes',-1)):
        reasons.append('操作时延待核或超限')
    if type(cap) is not int or not 0<card.get('net',0)<=cap:
        reasons.append('金额未核或超预算')
    if rule['version']=='delay-cap-v1' and not (card.get('qty')==100 and '11:00'<=at[11:16]<='11:15'
            and checks.get('anchor',0)>0 and 0<card.get('high',0)*10000<=checks['anchor']*10050):
        reasons.append('超出一手限价试验范围')
    maximum = card.get('valuation', {}).get('maximum')
    if not (card.get('at')==at and card.get('day')==day and card.get('ledger') and at<card.get('until','')
            and card.get('qty',0)>0 and card.get('action') in rule['actions']
            and maximum is not None and (personal or maximum < .10) and not card.get('research_only')):
        reasons.append('计划无效或回撤触限')
    revoked = {r['approval'] for r in previous if r['status']=='停用' and r['approval']}
    if approval in revoked:
        reasons.append('该批准已撤回')
    if rule.get('stop'):
        reasons.insert(0,rule['stop'])
    old = previous[-1] if previous else None
    stopped = rule.get('stop') or approval in revoked or (old and old['status']=='限定使用' and reasons)
    status = '停用' if stopped else ('观察' if reasons else '限定使用')
    return dict(key=key, at=at, status=status, reasons=reasons, forward=forward,
                ledger=card.get('ledger'), action=card.get('action'), plan_id=card.get('plan_id'),
                grade=checks.get('grade') if status=='限定使用' else None,
                approval=old['approval'] if stopped and old and old['status']=='限定使用' else approval,
                budget=cap, expires=grant.get('until'), previous_version=grant.get('previous_version'),
                qty=card['qty'] if status=='限定使用' else 0,
                risk={k:card.get(k) for k in ('positions','sellable','before','drawdown','check')})


def execution(account, events, plans):
    """按已确认委托关联计划，后验价格由调用方按同一窗口提供。单价厘，费用分。"""
    book = wealth_book.replay(account, events)
    orders = {e['id']:e for e in events if e['kind']=='order'}
    fees = {(e['day'],e['deal']):e['fee'] for e in events if e['kind']=='fee'}
    rows, skipped, seen = [], [], set()
    for p in plans:
        order = orders.get(p.get('order'))
        if p['account']!=account or (p.get('order') and not order):
            raise ValueError('委托或账户待核')
        if not order:
            skipped.append(p['id'])
            continue
        lag = (datetime.fromisoformat(order['at'])-datetime.fromisoformat(p['at'])).total_seconds()
        if lag<0 or order['id'] in seen or (order['code'],order['side'])!=(p['code'],p['side']):
            raise ValueError('重复或错配委托')
        seen.add(order['id'])
        fills = [e for e in events if e['kind']=='fill' and e['order']==order['id']]
        qty = sum(e['qty'] for e in fills)
        price = sum(e['qty']*e['price'] for e in fills)/qty if qty else None
        sale = p['side']=='sell'
        rows.append(dict(id=p['id'], seconds=lag, qty=qty, status=book['orders'][order['id']]['status'],
                         fee=sum(fees.get((e['at'][:10],e['deal']),e['fee']) for e in fills),
                         slip=(price-p['anchor'])*(-1 if sale else 1) if qty else None,
                         early=max(0,p['later_high']-price) if sale and qty and p.get('later_high') else None,
                         giveback=max(0,p['prior_high']-price) if sale and qty and p.get('prior_high') else None))
    return dict(rows=rows, skipped=skipped, unmatched=sorted(orders.keys()-seen), reconciliation=book['reconciliation'])
