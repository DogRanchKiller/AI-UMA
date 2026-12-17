"""离线试用的估值链、模拟前置检查与网页消息。"""
from datetime import datetime

from . import wealth_book, wealth_plan


def prerequisites(batch, day, *, book_checked=False):
    missing = []
    if batch.get('day') != day or batch.get('mode') != 'live':
        missing.append('缺当日实采')
    if batch.get('forward_eligible') is not True:
        missing.append('观察批次不计前向成绩')
    if batch.get('issues') or not batch.get('receipt'):
        missing.append('行情时点或回执待核')
    if not book_checked:
        missing.append('账户与费用待核')
    return missing


def replay_versions(sample, *, budget=None):
    """按相同样例成交和报价比较不同预算，试算数量不会转为成交。"""
    plan = sample['plan']
    cfg = wealth_plan.Trial(**sample['trial']) if budget is None else budget
    cards, events = [], []
    consumed = 0
    for original, item in zip(sample['cards'], sample['inputs'], strict=True):
        events.extend(sample['events'][consumed:item['events']])
        consumed = item['events']
        card = wealth_plan.review(dict(plan, check=item['check']), item['at'], events,
                                  {plan['code']:item['quote']}, sample['assets'], cfg,
                                  previous=cards[-1] if cards else None, **item['extra'])
        if 'mark' in card:
            events.append(card.pop('mark'))
        cards.append(dict(card, label=original['label'], note=original['note']))
    return cards, events


def budget_comparison(data):
    """对照固定样例的风险区间两端，仅返回同一版的试算结果。"""
    sample = dict(data['replay'], cards=data['cards'])
    rows = []
    for rates in ((50,150,200), (150,300,500)):
        cfg = wealth_plan.PersonalTrial(first_loss=rates[0], cumulative=rates[1], portfolio=rates[2],
                                        sector=sample['trial']['sector'])
        cards, events = replay_versions(sample, budget=cfg)
        if events != sample['ledger']:
            raise ValueError('预算对照与样例账本不一致')
        versions = []
        for card, original in zip(cards, data['cards'], strict=True):
            if any(card[k]!=original[k] for k in ('at','version','code','account','equity','positions','cash')):
                raise ValueError('预算对照与原计划版本不一致')
            versions.append({k:card.get(k) for k in ('qty','loss','requested_risk','risk_state','reason')})
        rows.append(dict(rates=rates, sector=cfg.sector, versions=versions))
    return rows


def timeline(sample, root):
    """仅保存原样例事件和估值。"""
    account = sample['plan']['account']
    cards, events = replay_versions(sample)
    saved, _ = wealth_book.load(root, account)
    if saved != events[:len(saved)]:
        raise ValueError('样例事件版本不一致')
    for event in events[len(saved):]:
        wealth_book.confirm(root, account, event)
    return cards


def delayed_reviews(sample, reminder):
    """10:00 之后没有委托的独立样例。每个时点只使用本档虚构报价。"""
    plan = sample['plan']
    if reminder['positions'] or reminder['reserved'] or reminder['at'][11:16] != '10:00':
        raise ValueError('仅适用空仓且尚未委托的 10:00 提醒')
    rows = {}
    for hm, price in [('10:05',9.99),('10:10',10),('10:13',10.3),('10:15',9.98),('10:16',10),('跳过',10)]:
        stamp = plan['day']+'T'+('10:00' if hm=='跳过' else hm)
        q = dict(price=price, quote_at=datetime.fromisoformat(stamp).strftime('%Y%m%d%H%M01'),
                 collected_at=stamp+':02+08:00', issues=[], amount=10000, volume=1000)
        check = '下一交易日 09:25' if hm=='跳过' else ('10:16' if hm<'10:16' else '11:30')
        card = wealth_plan.review(dict(plan, check=check),
                                  stamp+':05', sample['events'][:1], {plan['code']:q}, sample['assets'],
                                  wealth_plan.Trial(**sample['trial']), previous=reminder,
                                  change='主动跳过，本日不再参与' if hm=='跳过' else '')
        rows[hm] = dict(card, label='主动跳过' if hm=='跳过' else '延时复评', note='未委托，资金未占用')
    return rows


ROUTINE = {'08:30':'盘前', '11:35':'午间', '14:30':'尾盘', '16:30':'收盘'}
ALERTS = ('风险变化', '计划失效', '主线变化', '持续故障', '日终修订', '撤销')


def inbox(events, now, *, quiet=False, failed=False, previous=()):
    """从完整事件流重建网页。上批记录只用于排除已预览或静默的事件，预览不表示送达。"""
    current = datetime.fromisoformat(now)
    rows, delivered, pending = {}, [], {}
    prior = {r['key']:r for r in previous}
    seen = set()
    for e in sorted(events, key=lambda x:x['at']):
        when = datetime.fromisoformat(e['at'])
        if when > current:
            continue
        kind, day, hm = e['kind'], e['at'][:10], e['at'][11:16]
        identity = (day, kind, hm if kind=='例行' else str(e['id']))
        if identity in seen:
            continue
        seen.add(identity)
        if kind == '普通波动':
            pending.setdefault(day, set()).add(e['id'])
            continue
        if kind not in ('例行', *ALERTS) or kind=='例行' and hm not in ROUTINE:
            raise ValueError('未知消息类型')
        title = ROUTINE[hm] if kind == '例行' else kind
        key = '/'.join(identity)
        old = prior.get(key, {})
        change = ''
        if kind in ('撤销', '计划失效', '日终修订') and e.get('replaces'):
            for row in rows.values():
                if row['at'][:10] == day and row['id'] == e['replaces']:
                    row['status'] = '已撤销' if kind == '撤销' else '已替代'
                    change = f"{row['at'][11:16]} {row['title']}{row['status']}"
        merged = len(pending.pop(day, ())) if kind == '例行' else 0
        status = ('已过期' if datetime.fromisoformat(e['until']) <= current else
                  '待数据' if not e.get('ready', True) else '已预览' if old.get('previewed') else
                  '静默' if kind == '例行' and (quiet or old.get('status')=='静默') else
                  '模拟失败' if failed else '仅预览')
        rows[key] = dict(key=key, id=e['id'], at=e['at'], version=e['version'], title=title, status=status,
                         change=change, previewed=old.get('previewed'), failed_at=old.get('failed_at'),
                         merged=merged, text=title+' · '+('普通变化已汇总，' if merged else '')+'请到消息中心核对。')
    for row in rows.values():
        if row['status'] == '模拟失败' and not row['failed_at']:
            row['failed_at'] = now
        if row['status'] == '仅预览':
            row['previewed'] = now
            delivered.append(row['text'])
    return dict(rows=list(reversed(rows.values())), previews=delivered, pending=sum(map(len,pending.values())))


def message_replay(cards):
    """W06 虚构账户的消息时钟。复评后才到的例行批次单独标时，收盘演练中断与恢复。"""
    day = cards[-1]['day'] + 'T'
    events = []
    for hm, kind, version, until, replaces in [
        ('08:30','例行',1,'09:25',''), ('10:00','普通波动',3,'11:35',''),
        ('10:01','普通波动',4,'11:35',''), ('10:13','计划失效',6,'10:14',''),
        ('10:14','撤销',7,'11:30','10:13'), ('11:35','例行',8,'13:00',''),
        ('14:30','例行',9,'15:00',''), ('16:30','例行',10,'18:00',''),
        ('16:45','日终修订',10,'18:00','16:30')]:
        events.append(dict(id=hm, at=day+hm, kind=kind, version=version, until=day+until, replaces=replaces))
    snapshots, rows = {}, []
    for card in cards:
        v = card['version']
        at = {1:'08:30',8:'11:35',10:'16:50'}.get(v, card['at'][11:16])
        if v == 10:
            for hm in ('16:30','16:45'):
                rows = inbox(events, day+hm, failed=True, previous=rows)['rows']
        rows = inbox(events, day+at, previous=rows)['rows']
        snapshots[v] = dict(at=day+at, rows=rows)
    return snapshots
