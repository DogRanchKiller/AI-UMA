"""按服务端指定的账户核对交割单。预览不落盘，确认时重核表单和账本版本。"""
import csv
from datetime import datetime
from decimal import Decimal
import hmac
import io
import json
import re
import secrets
import threading

from . import wealth_book as book
from .wealth_book import ETF_TYPE, PERSONAL_INSTRUMENTS, STOCK_TYPE, matched
from .minute import BJ

ACCOUNT = 'sample-statement'
HEADERS = dict(成交时间='at', 证券代码='code', 买卖方向='side', 成交数量='qty',
               成交价格='price', 费用='fee', 成交编号='deal', 委托编号='order')
SIDES = {'买入': 'buy', '卖出': 'sell'}
# 只认候选版已经列出的两只场内交易样例，同号段还可能有跨境等其他品种。
SAMPLE_ETFS = {'510300': '沪深300ETF', '510880': '红利ETF'}


def number(value, scale=0):
    suffix = rf'(?:\.[0-9]{{1,{scale}}})?' if scale else ''
    if not isinstance(value, str) or not re.fullmatch('[0-9]{1,9}'+suffix, value):
        raise ValueError(f'请填写非负数，最多 {scale} 位小数')
    return int(Decimal(value)*10**scale)


def symbol(value, account=ACCOUNT):
    if not isinstance(value, str):
        raise ValueError('证券代码须为六位文本')
    if account == 'personal' and value in PERSONAL_INSTRUMENTS:
        return PERSONAL_INSTRUMENTS[value].market + value
    if value in SAMPLE_ETFS:
        return 'sh' + value
    if not re.fullmatch(r'(?:60[0135]|00[0123])[0-9]{3}', value):
        if account == 'personal':
            raise ValueError('请核对六位代码，个人账本尚未识别该品种')
        raise ValueError('仅支持沪深主板六位代码及样例 ETF 510300、510880')
    return ('sh' if value.startswith('6') else 'sz') + value


def identifier(value):
    if not re.fullmatch('[a-zA-Z0-9_-]{1,40}', value):
        raise ValueError('编号请用 1–40 位字母、数字、下划线或短横线')
    return value


def stamp(text):
    try:
        return datetime.strptime(text.replace('T',' '), '%Y-%m-%d %H:%M:%S').isoformat()
    except ValueError:
        raise ValueError('请填写北京时间，格式为 年-月-日 时:分:秒') from None


def trade(form, account=ACCOUNT):
    code = symbol(form['code'], account)
    asset = book.instrument(code).asset
    if 'asset' in form and form['asset'] != asset:
        raise ValueError(f'证券类别与代码不符，{form["code"]} 的样例类别为{asset}')
    qty, price = number(form['qty']), number(form['price'], 3)
    if not qty or not price or form['side'] not in SIDES:
        raise ValueError('请核对方向、数量和价格')
    if not form.get('fee'):
        raise ValueError('请填写本笔费用合计，未知费用待核')
    return dict(at=stamp(form['at']), code=code, side=SIDES[form['side']],
                qty=qty, price=price, fee=number(form['fee'], 2),
                order=identifier(form['order']) if form.get('order') else '',
                deal=identifier(form['deal']) if form.get('deal') else '')


def parse(raw):
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        try:
            text = raw.decode('gb18030')
        except UnicodeDecodeError:
            raise ValueError('请使用 UTF-8 或 GB18030 文本') from None
    reader = csv.reader(io.StringIO(text, newline=''), delimiter='\t' if '\t' in text.partition('\n')[0] else ',', strict=True)
    header = [x.strip() for x in next(reader, [])]
    fields = dict(HEADERS, 证券类别='asset') if '证券类别' in header else HEADERS
    if set(header) != fields.keys() or len(header) != len(fields):
        raise ValueError('请按样例八列表头导入，可另加一列证券类别')
    forms = []
    for row in reader:
        if not row:
            continue
        if len(row) != len(header) or len(forms) >= 500:
            raise ValueError(f'第 {reader.line_num} 行列数不符或超过 500 笔')
        form = {fields[k]: v.strip() for k,v in zip(header,row)}
        try:
            form['at'] = trade(form)['at']
        except ValueError as exc:
            raise ValueError(f'第 {reader.line_num} 行，{exc}') from None
        forms.append(form)
    if not forms:
        raise ValueError('没有可核对的成交')
    return sorted(forms, key=lambda f: f['at'])


def compare(row, deals):
    day = row['at'][:10]
    if not row['deal']:
        candidates = [deal for (d,deal),old in deals.items() if day==d and
                      (not row.get('order') or row['order']==old['order']) and
                      all(old[k]==row[k] for k in ('code','side','qty','price'))]
        return '待匹配', '同日候选 '+ '、'.join(candidates) if candidates else '请补核成交编号'
    old = deals.get((day,row['deal']))
    if not old:
        return '待确认', ''
    if any(old[k]!=row[k] for k in ('at','code','side','price','qty')) or (row['order'] and row['order']!=old['order']):
        unit = _unit(old['code'])
        return '成交差异', f"原记录 {old['at']} {old['code']} {'买入' if old['side']=='buy' else '卖出'} {old['qty']} {unit} × {old['price']/1000:g} 元，委托 {old['order']}"
    if old['fee'] != row['fee']:
        return '费用差异', f"原费用 {old['fee']/100:.2f} 元 → {row['fee']/100:.2f} 元"
    return '重复', '已经入账，跳过'


def statement(events, raw):
    deals = matched(events)
    rows = []
    for form in parse(raw):
        row = trade(form)
        status, note = compare(row, deals)
        if row['deal']:
            key = row['at'][:10],row['deal']
            if key in deals and 'id' not in deals[key]:
                status = '文件内重复' if status=='重复' else '文件内冲突'
                note = '请逐笔核对同一成交编号'
            deals.setdefault(key,row)
        fund = SAMPLE_ETFS.get(form['code'])
        if fund:
            note = '；'.join(filter(None, (note, f'{fund}，按份核对，费用取本笔填报合计')))
        rows.append(dict(form=form,status=status,note=note,asset=ETF_TYPE if fund else STOCK_TYPE,
                         unit='份' if fund else '股'))
    return dict(rows=rows)


def _unit(code):
    return book.instrument(code).unit


def entries(text, scales, account=ACCOUNT):
    for item in text.split(';'):
        if not item.strip():
            continue
        code,*values = item.split()
        if len(values)!=len(scales):
            raise ValueError('请按示例填写代码及对应数字，多行用英文分号隔开')
        yield symbol(code, account), [number(x,s) for x,s in zip(values,scales)]


def prepare(form, events, state, account=ACCOUNT):
    kind = form['kind']
    at = stamp(form['at'])
    event = dict(id=f'e.{len(events)+1}', at=at, account=account, kind=kind, confirmed=True, source='manual')
    action, note = '确认入账', ''
    if kind in ('fill','statement'):
        row = trade(form, account)
        deals = matched(events)
        status, note = compare(row, deals)
        if status in ('待匹配','重复'):
            raise ValueError(status+'，'+note)
        event.update(row, kind='fill', source='statement' if kind=='statement' else 'manual')
        old = deals.get((at[:10],row['deal']))
        difference = ''
        if old:
            difference = note+'，重新核对该笔可修正费用' if status=='费用差异' else '成交信息不符，请核实原始回报。'+note
        event = book.post_fill(events, event, original=old, difference=difference)
        if event['kind']=='dispute':
            pending = [e for e in events if e['kind']=='dispute' and e['id'] in state['disputes']
                       and e.get('original')==event['original'] and (e['day'], e['deal'])==(at[:10], row['deal'])]
            if not pending:
                action, note = '登记差异并冻结', event['difference']
            elif status=='费用差异' and any(e['reported']==row for e in pending):
                event.update(kind='fee', previous_fee=old['fee'])
                action = '确认修正费用'
            else:
                raise ValueError('该笔已冻结，请核实原记录并核对期末现金和持仓')
        elif row['order']:
            order = state['orders'].get(row['order'])
            if not order or any(order[k]!=row[k] for k in ('code','side')):
                raise ValueError('委托不存在或代码、方向不符，请先登记原委托')
        else:
            if any(o['remaining'] and o['code']==row['code'] and o['side']==row['side'] for o in state['orders'].values()):
                raise ValueError('已有同向余单，请核对并填入委托编号')
            event['order'] = event['id']
        if event['kind']=='fill' and 'trade_at' in event:
            note = f"补记成交 {at}，按账本时点 {event['at']} 入账"
    elif kind=='order':
        row = trade(form, account)
        event.update(row, id=identifier(row['order']))
    elif kind in ('cancel','reject'):
        event['order'] = identifier(form['order'])
        if event['order'] not in state['orders']:
            raise ValueError('未找到委托')
    elif kind=='open':
        event.update(cash=number(form['cash'],2), lots=[], prices={})
        for code,(qty,free,cost,price) in entries(form['lots'],[0,0,2,3], account):
            event['lots'].append(dict(code=code,qty=qty,sellable=free,cost=cost))
            event['prices'][code] = price
    elif kind in ('flow','mark','reconcile'):
        values = {}
        for code,(n,) in entries(form['values'],[0 if kind=='reconcile' else 3], account):
            if code in values:
                raise ValueError('请合并相同代码')
            values[code] = n
        if kind=='reconcile':
            event.update(cash=number(form['cash'],2),positions=values,resolves=list(state['disputes']))
            diff = event['cash']-state['cash']
            gaps = []
            for code in sorted(values.keys() | state['positions'].keys()):
                delta = values.get(code, 0) - state['positions'].get(code, 0)
                if delta:
                    unit = _unit(code)
                    gaps.append(f'{code} {delta:+d} {unit}')
            note = f'回报减账本，现金 {diff/100:+.2f} 元，持仓 '+('、'.join(gaps) or '相符')
            action = '登记差异并冻结' if diff or gaps else '确认余额并解除差异' if state['disputes'] else '确认对账'
        else:
            event.update(prices=values)
            if kind=='flow':
                event['amount'] = number(form['amount'].removeprefix('-'),2)*(-1 if form['amount'].startswith('-') else 1)
    elif account=='personal' and kind in ('reserve','release','pause','resume'):
        if kind=='reserve':
            amount = number(form['amount'],2)
            if amount > state['available'] - state['earmarked']:
                raise ValueError('预留超过当前可安排余额')
            event.update(amount=amount, purpose=form['purpose'].strip(), review_at=stamp(form['review_at']))
        if kind=='release':
            if form['reserve'] not in state['reserves']:
                raise ValueError('请核对预留编号')
            event['reserve'] = form['reserve']
    elif kind=='dividend':
        event.update(code=symbol(form['code'], account), amount=number(form['amount'],2),bonus=number(form['bonus']),available=False)
        if not event['bonus'] and not event['amount']:
            raise ValueError('请填写分红或送股数量')
    else:
        raise ValueError('不支持这项账务操作')
    return event,action,note


_PERSONAL_FIELDS = {
    'open': 'cash lots', 'fill': 'code side qty price fee deal order',
    'order': 'code side qty price fee order', 'cancel': 'order', 'reject': 'order',
    'dividend': 'code amount bonus', 'flow': 'amount values', 'mark': 'values',
    'reconcile': 'cash values', 'reserve': 'amount purpose review_at', 'release': 'reserve',
    'pause': '', 'resume': '',
}


def _personal_request(req):
    """手机只传对应业务的表单字段，交割单解析留在本机。"""
    op = req['op']
    if op == 'read' and len(req) == 1:
        return
    if op not in ('preview', 'confirm'):
        raise ValueError('个人账本只接受本人确认的账务字段')
    allowed = {'op', 'form'} if op == 'preview' else {'op', 'form', 'signature', 'confirmed'}
    form = req['form']
    fields = _PERSONAL_FIELDS.get(form['kind'])
    if (req.keys() - allowed or fields is None or form.keys() - {'at', 'kind', *fields.split()}
            or not all(isinstance(v, str) for v in form.values())):
        raise ValueError('请只填写本次账务所需字段，原件保留在本机')


class Ledger:
    def __init__(self, root, archives=None, *, personal_data=None):
        self.account = 'personal' if personal_data is not None else ACCOUNT
        self.root = personal_data if personal_data is not None else root
        self.formal = self.account == 'personal' and (self.root.parent/'formal_enabled').is_file()
        self.archives = archives
        self.lock = threading.Lock()
        self.key = secrets.token_bytes(32)

    def dispatch(self, raw, file=False):
        with self.lock:
            account = self.account
            if file and account == 'personal':
                raise ValueError('交割单原件保留在本机')
            if self.formal and not all((self.root.parent/f'{flag}_enabled').is_file()
                                       for flag in ('formal', 'independent', 'personal_book')):
                # 只读工作台也从空账的 read 取得行情和模拟对照。
                if json.loads(raw) != {'op':'read'} or any((self.root/'personal').glob('*.json')):
                    raise ValueError('个人账本未启用')
            events, head = book.load(self.root, account)
            if file:
                return statement(events,raw)
            req = json.loads(raw)
            if account == 'personal':
                _personal_request(req)
            state = book.replay(account,events) if events else dict(version=0)
            if req['op']=='read':
                if account=='personal':
                    from .wealth_policy import desk_review
                    return dict(state=state, events=events, head=head, scenarios=False,
                                 **desk_review(self.root, state, snapshot=(events, head)))
                return dict(state=state, events=events, head=head, scenarios=bool(self.archives))
            if req['op']=='review':
                from .wealth_review import read_review
                if not events or req.get('head')!=head or req.get('account')!=ACCOUNT:
                    raise ValueError('请刷新样例账本后重新复盘')
                return read_review(self.root,self.archives,events,req.get('at'))
            if req['op']=='compare':
                from .wealth_scenario import compare
                if not self.archives or not events or req.get('head')!=head or req.get('account')!=ACCOUNT:
                    raise ValueError('请核对封存目录并刷新样例账本')
                exposed = set(state['positions']) | {o['code'] for o in state['orders'].values() if o['remaining']}
                if any(code[2:] in SAMPLE_ETFS for code in exposed):
                    raise ValueError('ETF 持仓或余单仅供样例对账，个人费用与策略待核')
                try:
                    return compare(self.archives, events, state, req['at'])
                except (KeyError, TypeError, IndexError, EOFError, OSError, json.JSONDecodeError):
                    raise ValueError('资料不完整，暂停试算，请核对原档') from None
            if req['op'] not in ('preview','confirm'):
                raise ValueError('未知操作')
            form = req['form']
            signature = hmac.digest(self.key,json.dumps([head,form],sort_keys=True).encode(),'sha256').hex()
            if req['op']=='confirm' and (req.get('confirmed') is not True or not hmac.compare_digest(signature,req.get('signature',''))):
                raise ValueError('账本或输入已变化，请刷新后重新核对')
            if not events and form['kind']!='open':
                raise ValueError('请先在投资页开立账本')
            event,action,note = prepare(form,events,state,account)
            if account == 'personal' and datetime.fromisoformat(event['at']) > datetime.now(BJ).replace(tzinfo=None):
                raise ValueError('账务时间晚于当前北京时间，请核对实际发生时间')
            after = book.replay(account,events+[event])
            if req['op']=='preview':
                return dict(signature=signature,action=action,note=note,cash=after['cash'],reserved=after['reserved'],
                            change=after['cash']-state.get('cash',0),positions=after['positions'],available=after['available'])
            result = book.confirm(self.root,account,event)
            return dict(result=result,version=after['version'])
