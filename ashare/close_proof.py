"""主站、财富进程和只读探针共用的收盘凭据。只依赖标准库。"""
from datetime import date, datetime
import gzip
from hashlib import sha256
import json
import re

from . import evo_store, exchange_calendar, paths, research_levels, review_receipts


def seal(folder, day, stage):
    files = list(folder.glob(stage+'-*.json.gz'))
    if len(files) != 1:
        raise ValueError(stage+' 缺唯一封存')
    raw = gzip.decompress(files[0].read_bytes())
    report = json.loads(raw)
    digest = sha256(raw).hexdigest()
    revision = report['receipt']
    if (files[0].name != f'{stage}-{digest}.json.gz' or report['mode'] != 'live'
            or report['day'] != day or report['stage'] != stage or not re.fullmatch('[a-f0-9]{64}', revision)
            or sha256((folder/(revision+'.json')).read_bytes()).hexdigest() != revision
            or (folder/(stage+'.done')).read_text('utf8') != f'{day} {stage} {digest[:12]}'):
        raise ValueError(stage+' 封存、回执与完成标记不符')
    return digest, report['issues']


def final_scan(data, day, cutoff):
    scan = json.loads((data/'automation'/day/'2045-scout-local.json').read_bytes())
    start = datetime.fromisoformat(day+'T20:45:00+08:00')
    if (scan['day'] != day or not re.fullmatch('[a-f0-9]{64}', scan.get('finance_version') or '')
            or not start <= datetime.fromisoformat(scan['at']) <= cutoff):
        raise ValueError('末次初筛日期、版本或时点待核')
    return scan


def binding(data, day, scan, cutoff):
    version = scan['finance_version']
    target = str(exchange_calendar.next_session(date.fromisoformat(day)))
    file = data/'ai_million/research'/f'{target}.json'
    plan = json.loads(file.read_bytes()) if file.is_file() else {}
    if (not plan or plan.get('day') != day or plan.get('target') != target or not plan.get('model')
            or plan['model']=='隔离验证' or plan.get('study',{}).get('version') != version
            or not plan.get('reviewed_at') or not plan.get('finished_at')
            or not datetime.fromisoformat(scan['at']) <= datetime.fromisoformat(plan['reviewed_at'])
            <= datetime.fromisoformat(plan['finished_at']) <= cutoff):
        return dict(financeVersion=version, decisionId=None)
    return dict(financeVersion=version, decisionId=plan.get('packet',{}).get('decision',{}).get('id'))


def verified_study(saved, scan, decision, *, data=None):
    return (_verified_receipts(saved, scan, decision)
            and not research_levels.issue(paths.DATA if data is None else data, saved, scan))


def _verified_receipts(saved, scan, decision):
    """只读复核新封存；旧答卷不能事后补成第三份独立分析。"""
    study = saved['study']
    qualification = study.get('qualification', {})
    if (qualification.get('verified') is not True or decision.get('verified') is not True
            or decision.get('qualification') != evo_store.digest(qualification)):
        return False
    proof = dict(saved['panel'], calls=saved['attempts'][-1][-1]['members'])
    calls = proof['calls']
    screens = [c for batch in saved['attempts'] for c in batch if c['stage']=='发现']
    return (saved['model']=='decision' and saved['version']==proof['version']==study['version']==scan['finance_version']
            and study['day']==scan['day'] and study['decision']==decision and proof['verified'] is True
            and proof['cutoff']==study['cutoff']==scan['at'] and proof['digest']==study['digest']
            and proof.pop('id')==decision['id']==evo_store.digest(proof)
            and not review_receipts.research_issues(calls, proof['digest'], screens)
            and all('ranked' in c['answer'] and 'excluded' in c['answer'] for c in calls.values())
            and calls['Maple']['answer']['checks'].keys()==proof['decisions'].keys()
            and [(c['codes'],c['answer']['codes'],c['answer']['reason']) for c in screens]
                == [(r['codes'],r['selected'],r['reason']) for r in study['rounds']]
            and decision['cost_fen']==qualification['cost_fen']==sum(c['cost_fen'] for c in [*screens,*calls.values()]))


def account_digest(plan):
    return evo_store.digest({k:plan[k] for k in ('packet','target','reports','status','reason','reviewed_at')})


def audit(data, plan):
    """计划状态与独立审核资格分别判定，主动空仓也要有原始审核凭据。"""
    day = plan.get('day')
    version = plan.get('study',{}).get('version')
    decision = plan.get('packet',{}).get('decision',{})
    if not day or not plan.get('model') or plan['model']=='隔离验证':
        return '缺正式研究回执'
    if not decision.get('id') or decision.get('verified') is not True:
        return '三模型身份及独立性待核'
    try:
        reviewed = datetime.fromisoformat(plan['reviewed_at'])
        finished = datetime.fromisoformat(plan['finished_at'])
        if (not reviewed <= finished or str(finished.astimezone(evo_store.BJ).date()) != day
                or str(exchange_calendar.next_session(date.fromisoformat(day)))!=plan['target']):
            return '事前审核时点或目标日待核'
        scan = final_scan(data, day, reviewed)
        if scan['finance_version'] != version:
            return '末次补数版本不符'
        saved = json.loads((data/'ai_million/studies'/day/(version+'.json')).read_bytes())
        if _verified_receipts(saved, scan, decision):
            formal = saved['study']['qualification']['formal']
            if (formal != [r['code'] for r in plan['study']['ranked']]
                    or any(r['plan']['action'] in ('买入','加仓') and r['code'] not in formal for r in plan['reports'])):
                return '新增仓位缺正式候选资格'
            positions = plan['packet']['positions']
            if (positions.keys() - {r['code'] for r in plan['reports']}
                    or any(r['code']!=r['plan']['code'] for r in plan['reports'])):
                return '持仓复评或预案代码待核'
            if plan['status'] != ('已有预案' if plan['reports'] else '主动空仓') or not plan['reason'].strip():
                return '账户判断与预案不符'
            if formal or positions or plan['reports'] or plan.get('attempts'):
                attempts = plan['attempts']
                if not attempts or not all(review_receipts.plan_verified(a['call']) for a in attempts):
                    return '账户复评模型、上下文或费用待核'
                last = attempts[-1]
                if (last['status']!=plan['status'] or last['finished_at']!=plan['finished_at']
                        or last['call']['model']!=plan['model'] or last.get('account_digest')!=account_digest(plan)
                        or not all(last['call'].get('trace',{}).get(k) for k in ('request_sha256','response_sha256'))):
                    return '账户复评原件与预案不符'
            if plan['status']=='主动空仓' and (saved['study']['status'] not in ('无合适机会','有研究候选')
                    or plan['ranking']['status']!='无合适机会' or not formal and saved['study']['status']!='无合适机会'):
                return '缺少主动空仓依据'
            return research_levels.issue(data, saved, scan)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        pass
    return '独立审核原始回执待核'


def reviewed_reports(data, plan):
    """仅原审核完整且新增策略事后失效时，保留独立于换入条件的原持仓复评。"""
    issue = audit(data, plan)
    if not issue:
        return '', plan['reports']
    if issue != research_levels.STRATEGY_CHANGED:
        return issue, []
    try:
        held = json.loads((data/'ai_million/account.json').read_bytes())['positions']
        exits = [r for r in plan['reports'] if r['code'] in plan['packet']['positions']
                 and held.get(r['code'],{}).get('qty',0) > 0 and r['plan']['action'] in ('持有','减仓','卖出','清仓')
                 and (not r['plan'].get('switch') or r['plan'].get('sell_without_replacement') is True)]
        return issue, exits
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return '当前持仓原件待核', []


def study_failure(data, day, cutoff):
    """深研可能在写次日计划前中断。只认同批次真实请求的状态，不推测失败原因。"""
    try:
        scan = final_scan(data,day,cutoff)
        version = scan['finance_version']
        saved = json.loads((data/'ai_million/studies'/day/(version+'.json')).read_bytes())
        if (saved['model']=='decision' and saved['version']==version
                and datetime.fromisoformat(scan['at']) <= datetime.fromisoformat(saved['at']) <= cutoff
                and saved['status'] in ('研究失败','请求结果待核','缺答降级','缺资料')):
            return saved['status']
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return '缺事前研究'
