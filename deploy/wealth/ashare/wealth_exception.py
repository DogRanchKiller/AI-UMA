"""固定虚构情景的逐笔复核。只记录演练决定，不写账户、委托或正式政策。"""
from contextlib import closing, nullcontext
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from .wealth_plan import Recovery
from .wealth_tasks import stamp
from .wealth_policy import assess, close_protection


_DAY = '2026-12-17T'
_AT = _DAY+'10:13:05'
_SCENES = {'pause': '暂停期 · 单笔申请', 'budget': '单笔预算 · 调高一档',
           'sector': '相关行业 · 集中度', 'limit': '回撤 10% · 停止新增',
           'missing': '策略资料待核', 'recovery': '回撤收窄 · 逐档恢复',
           'income': '收盘 · 盈利保护', 'deposit': '收盘 · 只有入金', 'unchecked': '收盘 · 验证待核'}
_STAGES = ((_DAY+'10:05:00', 1500), (_DAY+'10:10:00', 2500))
_NEXT = {'ready': ('request',), 'requested': ('approve', 'cancel'), 'approved': ('use', 'cancel')}
_STATUS = {'request': 'requested', 'approve': 'approved', 'cancel': 'ready', 'use': 'used',
           'first': 'first', 'upgrade': 'recovered', 'accept': 'accepted'}


def _sample(scene, status):
    account = 'sample-exception-'+scene
    qty = {'budget': 0, 'sector': 360, 'limit': 1000}.get(scene, 200)
    opening = dict(id='open', account=account, at=_DAY+'09:25:00', kind='open', source='manual',
                   confirmed=True, cash=2000000-qty*1000)
    if qty:
        opening.update(lots=[dict(code='乙', qty=qty, cost=qty*1000, sellable=qty)], prices={'乙':10000})
    events = [opening]
    mark = dict(id='dip', account=account, at=_DAY+'10:00:00', kind='mark', source='manual',
                confirmed=True, prices={'乙':3000})
    if scene in ('income', 'deposit', 'unchecked'):
        if scene == 'deposit':
            events.append(dict(mark, id='flow', kind='flow', amount=300000, prices={'乙':10000}))
        events.append(dict(mark, id='close', at=_DAY+'15:00:00', observation='收盘',
                           prices={'乙':10000 if scene == 'deposit' else 25000}))
        report = close_protection(account, _DAY+'15:05:00', events, risk_checked=True,
                                  strategy_checked=scene != 'unchecked', proposed_drawdown_bp=1100)
        return dict(close=report), ['accept'] if report['proposal'] and status == 'ready' else []

    if scene in ('pause', 'recovery'):
        events.append(mark)
    recovery = None
    if scene == 'recovery' and status != 'ready':
        recovery = Recovery(account, mark['at'], _STAGES[0][0], _STAGES, confirmed=True,
                            upgrades=(_STAGES[1][0],) if status == 'recovered' else ())
    plan = dict(account=account, id=scene, day=_AT[:10], code='甲', action='首选', low=9900,
                high=10000, stop=9500, target=300, start=_DAY+'10:00:00', until=_DAY+'10:16:00', check='10:16')
    quote = dict(issues=[], collected_at=_AT+'+08:00', quote_at='20261217101301', price=10, amount=100, volume=10)
    quotes = {'甲':quote, '乙':dict(quote, price={'limit':8, 'pause':3}.get(scene, 10))}
    scopes = {'budget':{'first_loss':100}, 'sector':{'sector':3500}, 'pause':{'pause':True},
              'limit':{'pause':True}, 'missing':{'first_loss':100}}
    result = assess(plan, _AT, events, quotes, {s:dict(lot=100, loss=500, sector='机械') for s in quotes},
                    market='偏弱' if scene == 'sector' else '有利', holdings='有利', groups={'机械':'制造'},
                    validation={'budget':'偏弱', 'missing':None}.get(scene, '有利'),
                    recovery=recovery, exception=scopes.get(scene))
    return _risk_view(result, status, scene, mark)


def _risk_view(result, status, scene, mark=None):
    row, case = result['regular'], result['exception']
    state = row['risk_state']
    data = dict(equity=row['equity'], drawdown=row['drawdown'], state=state, qty=row['qty'],
                reason=result.get('reason', row['reason']), gaps=result['gaps'], basis=result['basis'],
                case=case, room=row['valuation']['room'])
    if scene == 'recovery':
        # 两个时点均已到期。逐次重放本人决定，时间经过本身不升档。
        if not result['gaps'] and not row['drawdown'] and state['breach_at'] == mark['at']:
            if status in ('ready', 'first'):
                step = 0 if status == 'ready' else 1
                data['next_cap'] = _STAGES[step][1]
                return data, ['first' if step == 0 else 'upgrade']
        return data, []
    if not case:
        return data, []
    data['stress'] = max(case['after'][k] for k in ('gap', 'industry', 'index', 'locked', 'planned')) + case['fee']
    return data, list(_NEXT.get(status, ()))


def _current(data, index, suspended):
    """只从服务持有的演练档复算，网页不能指定账户、金额、报价或时钟。"""
    sample, cards = data['replay'], data['cards']
    card, item = cards[index], sample['inputs'][index]
    plan = dict(sample['plan'], check=item['check'])
    if plan['account']!='sample-office' or plan['code']!='样例甲':
        raise ValueError('只支持虚构计划')
    info = dict(index=index, version=card['version'], at=item['at'], until=plan['until'])
    view = dict(plan=info, case=None)
    if suspended:
        return dict(view, reason='本版已暂停，等待重新核价')
    if item['at']>=plan['until']:
        return dict(view, reason='本版已到期')
    if item['at']<plan['start']:
        return dict(view, reason='尚未到复评时间')
    if (card['account']!=plan['account'] or card['code']!=plan['code'] or card['version']!=index+1
            or card['at']!=item['at'] or card['until']!=plan['until'] or card.get('invalidated')):
        return dict(view, reason='当前计划资料已变，等待复评')
    plan.setdefault('id', f"{plan['day']}-{plan['code']}-{index+1}")
    result = assess(plan, item['at'], sample['ledger'][:card['ledger']], {plan['code']:item['quote']},
                    sample['assets'], previous=cards[index-1] if index else None, **item['extra'],
                    market='有利', holdings='有利', validation='偏弱', groups={'机械':'制造'},
                    exception={'first_loss':100})
    row = result['regular']
    if not result['exception']:
        return dict(view, reason=row['reason'] if not result['gaps'] else '、'.join(result['gaps'])+'待核')
    if any(row.get(k)!=card.get(k) for k in ('day','low','high','price','equity','positions','cash','reserved','check')):
        return dict(view, reason='计划与复算结果不一致，等待复评')
    info['price'] = row['price']
    info['digest'] = sha256(json.dumps([card,sample['trial']],sort_keys=True,allow_nan=False).encode()).hexdigest()
    view.update(_risk_view(result, 'ready', 'current')[0])
    return view


def _bound(db, data, payload, nonce):
    action = payload['action']
    now = datetime.fromisoformat(stamp())
    db.execute('CREATE TABLE IF NOT EXISTS replay_cursor (id INTEGER PRIMARY KEY, idx INTEGER, suspended INTEGER,'
               ' generation INTEGER, started TEXT)')
    db.execute('INSERT OR IGNORE INTO replay_cursor VALUES (1, ?, 0, 0, ?)', (len(data['cards'])-1, now.isoformat()))
    index, suspended, generation, started = db.execute('SELECT idx,suspended,generation,started FROM replay_cursor').fetchone()
    if action=='select':
        i, stop = payload['index'], payload['suspended']
        if type(i) is not int or not 0<=i<len(data['cards']) or type(stop) is not bool:
            raise ValueError('演练版本无效')
        if (index,suspended)!=(i,stop):
            index, suspended, generation, started = i, stop, generation+1, now.isoformat()
            db.execute('UPDATE replay_cursor SET idx=?, suspended=?, generation=?, started=?',
                       (index,suspended,generation,started))
    history = [dict(id=i,action=a) for i,a in db.execute(
        "SELECT id,action FROM decisions WHERE scene='current' ORDER BY id")]
    last = history[-1]['action'] if history else ''
    prior = json.loads(db.execute('SELECT snapshot FROM decisions WHERE id=?', (history[-1]['id'],)).fetchone()[0]) if last else None
    view = _current(data,index,suspended)
    plan = view['plan']
    # 回放从该版报价时刻开始计时，关页、重启、反复读取不延长窗口。
    duration = datetime.fromisoformat(plan['until'])-datetime.fromisoformat(plan['at'])
    deadline = datetime.fromisoformat(started)+duration
    plan.update(generation=generation, deadline=deadline.isoformat(timespec='milliseconds'))
    snapshot = json.dumps(view,sort_keys=True,allow_nan=False)

    def append(step, record):
        revision = db.execute("INSERT INTO decisions(scene,action,snapshot) VALUES ('current',?,?)",
                              (step,record)).lastrowid
        history.append(dict(id=revision,action=step))

    if last in ('request','approve'):
        old = prior['plan']
        if now>=datetime.fromisoformat(old['deadline']) or plan['at']>=old['until']:
            last='expired'
        elif view!=prior:
            last='stale'
        if last in ('expired','stale'):
            append(last,json.dumps(prior,sort_keys=True))
    if action in ('select','resume'):
        return dict(index=index, suspended=bool(suspended))

    def result():
        step = history[-1]['action'] if history else ''
        status = _STATUS.get(step,step or 'ready')
        revision = history[-1]['id'] if history else 0
        ticket = sha256(f'{nonce}:current:{revision}:{snapshot}'.encode()).hexdigest()
        actions = list(_NEXT.get(status,()))
        if status in ('expired','stale') and prior['plan']['generation']!=generation:
            actions=['request']
        if not view['case'] or now>=deadline:
            actions=[]
        if status=='ready' and now>=deadline:
            status='expired'
        return dict(view,scene='current',scenes=dict(_SCENES,current='当前演练计划'),status=status,
                    actions=actions,ticket=ticket,history=history,
                    remaining=max(0,int((deadline-now).total_seconds()*1000)))

    response = result()
    if action!='read':
        if action not in response['actions'] or response['ticket']!=payload['ticket']:
            return None  # 先提交自动到期或失效记录，再拒绝旧操作。
        append(action,snapshot)
        response = result()
    if history:
        response['recordPlan'] = (prior if action=='read' else view)['plan']
    return response


def handle(folder: Path, payload: dict, *, office=None) -> dict:
    """read 可选 scene。每次写入须回传上一步的 ticket、scene 并明确 confirmed=True。"""
    if not isinstance(payload, dict):
        raise ValueError('演练请求无效')
    action = payload.get('action')
    has_replay = office is not None and office.data.get('replay') and office.data.get('cards')
    if action in ('select','resume'):
        keys = {'action','index','suspended'} if action=='select' else {'action'}
        if not has_replay or payload.keys()!=keys:
            raise ValueError('演练版本无效')
    elif action == 'read':
        if payload.keys() - {'action', 'scene'}:
            raise ValueError('只可选择虚构情景')
    elif (not isinstance(action, str) or action not in _STATUS
          or payload.keys() != {'action', 'scene', 'ticket', 'confirmed'} or payload['confirmed'] is not True):
        raise ValueError('须本人逐次确认本次演练')
    scene = payload.get('scene', 'pause')
    if not isinstance(scene, str) or scene not in _SCENES and not (has_replay and scene=='current'):
        raise ValueError('请选择虚构情景')
    folder.mkdir(parents=True, exist_ok=True)
    with office.lock if office else nullcontext(), closing(sqlite3.connect(folder/'sample-exceptions.db')) as db, db:
        # 同一事务内重算、核对并追加决定，两个窗口不能同时消费同一笔。
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS decisions (id INTEGER PRIMARY KEY, scene TEXT, action TEXT,'
                   ' snapshot TEXT, recorded TEXT DEFAULT CURRENT_TIMESTAMP)')
        db.execute('CREATE TABLE IF NOT EXISTS trial (id INTEGER PRIMARY KEY, nonce TEXT)')
        db.execute('INSERT OR IGNORE INTO trial VALUES (1, hex(randomblob(16)))')
        nonce = db.execute('SELECT nonce FROM trial').fetchone()[0]
        if 'scene' not in payload:
            last = db.execute('SELECT scene FROM decisions ORDER BY id DESC LIMIT 1').fetchone()
            if last and (last[0]!='current' or has_replay):
                scene = last[0]
        if scene=='current' or action in ('select','resume'):
            result = _bound(db,office.data,payload,nonce)
            if result is None:
                db.commit()
                raise ValueError('演练步骤或资料已变，请重新读取本笔')
            return result
        history = [dict(id=i, action=a) for i, a in db.execute(
            'SELECT id, action FROM decisions WHERE scene=? ORDER BY id', (scene,))]

        def review():
            status = _STATUS[history[-1]['action']] if history else 'ready'
            revision = history[-1]['id'] if history else 0
            data, actions = _sample(scene, status)
            snapshot = json.dumps(data, sort_keys=True, allow_nan=False)
            if status in ('requested', 'approved', 'used', 'accepted'):
                prior = db.execute('SELECT snapshot FROM decisions WHERE id=?', (revision,)).fetchone()[0]
                if status in ('used', 'accepted'):
                    data = json.loads(prior)
                elif snapshot != prior:
                    actions = ['cancel']
                    data['stale'] = True
            ticket = sha256(f'{nonce}:{scene}:{revision}:{snapshot}'.encode()).hexdigest()
            scenes = dict(_SCENES,current='当前演练计划') if has_replay else _SCENES.copy()
            return dict(data, scene=scene, scenes=scenes, status=status, actions=actions,
                        ticket=ticket, history=history), snapshot

        view, snapshot = review()
        if action == 'read':
            return view
        if action not in view['actions'] or payload['ticket'] != view['ticket']:
            raise ValueError('演练步骤或资料已变，请重新读取本笔')
        revision = db.execute('INSERT INTO decisions(scene, action, snapshot) VALUES (?, ?, ?)',
                              (scene, action, snapshot)).lastrowid
        history.append(dict(id=revision, action=action))
        return review()[0]
