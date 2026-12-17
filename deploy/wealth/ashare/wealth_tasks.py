"""单个隔离服务使用的任务清单。计算期间释放锁，持仓检查走独立通道。"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import secrets
import threading

from .wealth_assistant import answer, exit_review
from . import wealth_plan, wealth_trial


def stamp():
    return datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None).isoformat(timespec='milliseconds')


class Office:
    def __init__(self, path, data, *, history=False):
        self.path, self.data = path, data
        self.lock = threading.RLock()
        self.state = json.loads(path.read_bytes()) if path.exists() else dict(tasks={}, memories={}, log=[], busy='')
        self.tasks = self.state['tasks']
        self.history = path.with_suffix('.chat.json') if history else None
        self.turns = json.loads(self.history.read_bytes()) if self.history and self.history.exists() else []
        self.expire()
        for task in self.tasks.values():
            if task['state']=='执行中':
                self.change(task, '排队', '重启，继续未完成步骤')
            elif task['state']=='等新档' and task['note'].startswith('输入或计算失败，'):
                # 旧版在异常分支也推进了一步，同批恢复时需要回到失败的步骤。
                task['cursor'] = max(0, task['cursor']-1)
                task['next'] = '继续'
                self.change(task, '排队', '重试旧版记录的失败步骤')
            elif (task['key']=='study' and task['state']=='等新档' and not task['success']
                  and task['note'].startswith('退出后 ')):
                for record in reversed(self.state['log']):
                    if record['key']=='study' and record['action']=='等新档 · '+task['note']:
                        task['success'] = record['at']
                        self.save('study', '从原步骤记录补记最近成功时间')
                        break
        self.event(data)

    def replace_turns(self, turns):
        tmp = self.history.with_suffix('.tmp')
        tmp.write_text(json.dumps(turns, ensure_ascii=False), encoding='utf8')
        tmp.replace(self.history)
        self.turns = turns

    def expire(self, now=None):
        with self.lock:
            cutoff = datetime.fromisoformat(now or stamp()) - timedelta(days=30)
            kept = [t for t in self.turns if datetime.fromisoformat(t['at']) > cutoff]
            if len(kept)!=len(self.turns):
                self.replace_turns(kept)
            memories = self.state['memories']
            for key, item in list(memories.items()):
                if item['status']=='待确认' and datetime.fromisoformat(item['at'])<=cutoff:
                    del memories[key]
                    self.save(key, '草稿到期')

    def record(self, question, reply, now=None):
        if self.history:
            with self.lock:
                now = now or stamp()
                self.expire(now)
                turn = dict(id=secrets.token_hex(12), at=now, question=question,
                            text=reply['text'], source=reply['source'], objects=reply['objects'])
                self.replace_turns([*self.turns, turn])
                reply.update(id=turn['id'], at=now)
        return reply

    def history_request(self, request, now=None):
        with self.lock:
            self.expire(now)
            if request['op']=='delete':
                kept = [t for t in self.turns if t['id']!=request['id']]
                if len(kept)==len(self.turns):
                    raise ValueError('对话不存在')
                self.replace_turns(kept)
            elif request['op']!='list':
                raise ValueError('未知操作')
            return dict(turns=self.turns[::-1])

    def batch(self, key):
        channel = 'industry' if key.startswith('watch-') else key
        return self.data.get('events', {}).get(channel, self.data['batch'])

    def save(self, key, action):
        self.state['log'].append(dict(at=stamp(), key=key, action=action))
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding='utf8')
        tmp.replace(self.path)

    def change(self, task, state, note):
        task.update(state=state, note=note, revision=task['revision']+1)
        self.save(task['key'], f'{state} · {note}')

    def create(self, key, title, source, rank, subject=''):
        with self.lock:
            if key in self.tasks:
                if source=='用户':
                    self.save(key, '重复委托已合并')
                return
            due = self.data['cards'][-2]['at'] if key=='review' else ''
            task = dict(key=key, title=title, subject=subject, source=source, owner='本机样例', priority=rank,
                        deadline=due or '待新档', next=due or '立即', success='', budget='0 元', cursor=0,
                        stop='完成一次' if key=='review' else '取消或完成核对', revision=0, event=self.batch(key))
            self.tasks[key] = task
            self.change(task, '排队', '等待复评' if due else '等待调度')

    def plan_task(self):
        # 从逐笔账本读取，提醒和决定共用一份状态，不写入可搬运的委托或记忆。
        if not self.data.get('replay') or not (self.path.parent/'sample-exceptions.db').exists():
            return None
        from .wealth_exception import handle
        view = handle(self.path.parent, dict(action='read',scene='current'), office=self)
        if not view['history']:
            return None
        plan = view['recordPlan']
        state, note = {
            'request': ('待本人批准','请在风险试算核对范围、金额和压力损失'),
            'approve': ('已批准','仅可模拟使用一次，仍可撤销'),
            'cancel': ('已取消','本人已撤销申请'),
            'use': ('已完成','已模拟使用一次'),
            'expired': ('已过期','超过有效时间，请重新复评'),
            'stale': ('已失效','计划已变，原申请不能使用'),
        }[view['history'][-1]['action']]
        return dict(key='exception-current', title=f"模拟第 {plan['version']} 版特例", readonly=True,
                    state=state, note=note, priority=1, source='风险试算', owner='本机样例', budget='0 元',
                    deadline=plan['deadline'].replace('T',' ')[:19], next='本人核对' if state in ('待本人批准','已批准') else '无',
                    cursor=len(view['history']), stop='限本笔一次', success='', event=plan['at'])

    def dispatch(self, request, now=None):
        with self.lock:
            now = now or stamp()
            op = request['op']
            state = self.state
            if state['busy'] and now>=state['busy']:
                state['busy']=''
                self.save('busy', '临时忙碌已到期')
            key = request.get('key','')
            memories = state['memories']
            if op=='risk':
                return self.risk(recalculate(self.data,request['index'],request.get('delay')))
            if op=='ask':
                q = request['question'].strip()
                if not q or len(q)>160:
                    raise ValueError('请填写 160 字内的问题')
                if '跟踪' in q and '取消' not in q:
                    sector = next((v[1] for v in self.data['summary'].values() if v[1] and v[1] in q), None)
                    if not sector:
                        return self.record(q, dict(text='请写出归档中的行业，如长期跟踪汽车零部件。', objects=[], source='任务中心'), now)
                    self.create('watch-'+sector, '长期跟踪'+sector, '用户', 3, sector)
                elif '下午' in q and '复评' in q:
                    self.create('review', '下午 14:30 复评样例甲', '用户', 2)
                elif '止盈' in q and '研究' in q and '止盈后' not in q:
                    self.create('study', '止盈研究', '用户', 4)
                else:
                    reply = answer(self.data, request, [m['value'] for m in memories.values() if m['status']=='已确认'])
                    return self.record(q, reply, now)
                return self.record(q, dict(text='请在任务中心查看进度。重复委托合并，已取消的跟踪不会恢复。', source='任务中心', objects=[]), now)
            self.expire(now)
            if op=='busy':
                state['busy'] = '' if state['busy'] else (datetime.fromisoformat(now)+timedelta(minutes=15)).isoformat()
                self.save('busy', '暂停普通提醒 15 分钟' if state['busy'] else '已恢复普通提醒')
            elif op=='remember':
                value = request['value'].strip()
                kind = request.get('kind','偏好')
                if kind not in ('偏好','规则') or not value or len(value)>120:
                    raise ValueError('请填写偏好')
                if key and key not in memories:
                    raise ValueError('偏好已删除')
                if key:
                    self.forget_answers(key)
                number = len(state['log'])+1
                while not key and f'm{number}' in memories:
                    number += 1
                key = key or f'm{number}'
                memories[key] = dict(value=value, kind=kind, at=now, source=request['page'], status='待确认')
                self.save(key, kind+'待确认')
            elif op=='暂停记忆' and memories[key]['status']=='待确认':
                # 草稿尚未启用，保持原到期时间。
                pass
            elif op in ('确认','暂停记忆','删除'):
                if op!='确认':
                    self.forget_answers(key)
                if op=='删除':
                    del memories[key]
                else:
                    memories[key]['status']='已确认' if op=='确认' else '暂停'
                self.save(key, op)
            elif op=='删除任务':
                if self.tasks[key]['source']!='用户':
                    raise ValueError('只能删除本人委托')
                task = self.tasks.pop(key)
                task['revision'] += 1
                for row in state['log']:
                    if row['key']==key:
                        digest = sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
                        row.update(key='任务中心', action='委托已删除', removed=digest)
                self.save('任务中心', '删除本人委托')
            elif op in ('暂停','恢复','取消','提优先级','降优先级'):
                t = self.tasks[key]
                if t['state'] in ('已完成','已取消'):
                    raise ValueError('已结束')
                if op in ('提优先级','降优先级'):
                    t['priority']=max(2,min(5,t['priority']+(-1 if op=='提优先级' else 1)))
                    self.save(key, op)
                elif op=='恢复' and t['state'] in ('已暂停', '执行失败'):
                    t.update(failures=0, next='继续')
                    self.change(t, '排队', '从断点恢复')
                elif op=='暂停':
                    self.change(t, '已暂停', '用户暂停')
                elif op=='取消':
                    t['next']='无'
                    self.change(t, '已取消', '用户取消')
            elif op!='state':
                raise ValueError('未知操作')
            tasks=list(self.tasks.values())
            notices=[t['title']+' · '+t['note'] for t in tasks if t['state'] in ('待重试','执行失败')
                     or t['state'] in ('已完成','等新档') and (not state['busy'] or t['priority']<=2)]
            if plan := self.plan_task():
                tasks.append(plan)
                if plan['state'] in ('待本人批准','已批准'):
                    notices.insert(0, f"{plan['title']} · {plan['state']} · {plan['note']}")
            return deepcopy(dict(tasks=tasks, memories=memories, busy=state['busy'], notices=notices,
                                 log=state['log'][-10:]))

    def forget_answers(self, key):
        value = self.state['memories'][key]['value']
        kept = [t for t in self.turns if t['source']!='已确认记忆' or value not in t['text']]
        if len(kept)!=len(self.turns):
            self.replace_turns(kept)

    def event(self, data):
        with self.lock:
            self.data = data
            self.plan_task()
            alerts = {'gap': data['gaps'] or data.get('alert'), 'model': data['unanswered'] or data.get('missingAnswers')}
            if alerts['gap']:
                self.create('gap', '复查缺档', '行情巡检', 2)
            if alerts['model']:
                self.create('model', '盲评缺答', '研究巡检', 4)
            for task in self.tasks.values():
                key, state = task['key'], task['state']
                batch = self.batch(key)
                if task['event']==batch or key=='review' or state=='已取消':
                    continue
                # 旧盲评只记日期和计数。首次补上同批摘要，随后仍识别同日修订。
                if (key=='model' and state=='等新档' and 'missingAnswers' in data
                        and task['event']==batch.rpartition(' ')[0]):
                    task['event'] = batch
                    self.save(key, '补记盲评摘要，沿用原批次')
                    continue
                if state=='已完成' and not alerts.get(key):
                    continue
                task.update(event=batch, cursor=0, failures=0, next='继续')
                self.change(task, '已暂停' if state=='已暂停' else '排队', '收到新档')

    def risk(self, card):
        with self.lock:
            result = dict(priority=1, version=card['version'], risk=card['valuation']['risk'],
                          remaining=card.get('remaining',0), drawdown=card['drawdown'], at=stamp())
            self.state['risk'] = result
            self.save('risk', f"持仓复核 · 第 {card['version']} 版 · {result['risk']}")
            return result

    def step(self, now=None):
        with self.lock:
            now = now or stamp()
            current = datetime.fromisoformat(now)
            ready = [t for t in self.tasks.values() if
                     (t['state']=='排队' or t['state']=='待重试' and current>=datetime.fromisoformat(t['next']))
                     and (t['key']!='review' or current>=datetime.fromisoformat(t['deadline']))]
            if not ready:
                return False
            task = min(ready, key=lambda t:(t['priority'], t['key']!='review'))
            task['startedAt'] = now
            self.change(task,'执行中',f"{task['event']} · 步骤 {task['cursor']+1}")
            snapshot, batch = task.copy(), self.data
        try:
            status, note = evaluate(snapshot, batch)
        except Exception as exc:
            # 隔离单项计算，状态写盘错误仍由运行入口报告。
            with self.lock:
                if task['revision']==snapshot['revision']:
                    task['failures'] = task.get('failures', 0)+1
                    note = f"步骤 {task['cursor']+1} 失败，{type(exc).__name__}"
                    if task['failures']==1:
                        task['next'] = (current+timedelta(minutes=1)).isoformat(timespec='milliseconds')
                        self.change(task, '待重试', f"{note}，{task['next']} 起重试")
                    else:
                        task['next'] = '手动恢复' if task['key']=='review' else '新资料到达或手动恢复'
                        self.change(task, '执行失败', f"{note}，{task['next']}")
            return True
        with self.lock:
            if task['revision']==snapshot['revision']:
                task['cursor']+=1
                task['failures']=0
                task['next']={'排队':'继续','已完成':'无','等新档':'新资料到达'}[status]
                if status=='已完成' or status=='等新档' and (task['subject'] or task['key']=='study'):
                    task['success']=stamp()
                self.change(task,status,note)
        return True


def recalculate(data, index, delay=None):
    sample=data['replay']
    rows=data['cards']
    if delay:
        return wealth_trial.delayed_reviews(sample,rows[2])[delay]
    item=sample['inputs'][index]
    plan=dict(sample['plan'],check=item['check'])
    events=sample['ledger'][:rows[index]['ledger']]
    return wealth_plan.review(plan,item['at'],events,{plan['code']:item['quote']},sample['assets'],
                              wealth_plan.Trial(**sample['trial']), previous=rows[index-1] if index else None,
                              **item['extra'])


def evaluate(task, data):
    key = task['key']
    if key=='review':
        c=recalculate(data,len(data['cards'])-2)
        return '已完成', f"{c['at']} 第 {c['version']} 版，{c['reason']}，{c['valuation']['risk']}"
    if key=='model':
        if data['unanswered'] or data.get('missingAnswers') or not data['scored']:
            if 'missingAnswers' in data:
                return '等新档', (f"无人作答 {data['unanswered']} 题，缺 {data['missingAnswers']} 份逐题答复，"
                               f"事前可评 {data['scored']} 题，等待新样本")
            return '等新档', f"缺答 {data['unanswered']} 题，可评分 {data['scored']} 题，等待可评样本"
        return '已完成', '收到可评样本，转研究复核'
    if key=='gap':
        if detail := data.get('gapDetail'):
            if not data['gaps'] and not data['alert']:
                return '已完成','重点和轮巡报价均已核齐'
            issues = '、'.join(f'{k} {v}' for k,v in sorted(detail['reasons'].items()))
            status = '本批核验报警。' if data['alert'] else ''
            note = f"{status}不可用点数，重点 {detail['focus']}，轮巡 {detail['rotation']}。"
            return '等新档', note+(f'原因可重叠，{issues}。' if issues else '')+'待下批复核'
        if data.get('alert'):
            return '等新档', '本批行情未通过核验，等待新档'
        return ('等新档',f"过期报价 {data['gaps']} 条，待下批复核") if data['gaps'] else ('已完成','新档没有过期报价')
    if key=='study':
        if not task['cursor']:
            return '排队', f"已读取 {len(data['exits'])} 条历史退出样例"
        return '等新档', exit_review(data,'5')
    day, rows = data.get('industry', (data['marketDay'], data['summary']))
    group=[r for r in rows.values() if r[1]==task['subject']]
    missing=sum(not r[1] for r in rows.values())
    detail=f"已核 {len(group)} 只，上涨 {sum(r[2]>0 for r in group)} 只" if group or not missing else '暂无法确认行业家数'
    if missing:
        detail+=f'，名单中 {missing} 只行业待核'
    if data.get('industryFallback'):
        detail+='，行业含回退资料'
    return '等新档', f'{day} 归档名单 {detail}'
