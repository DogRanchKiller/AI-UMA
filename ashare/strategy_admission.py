"""统一版事前策略准入。只读本机登记、逐批封存、复核与授权原件。"""
from datetime import date
import json
from math import isclose, isfinite
from pathlib import Path
import re

from . import evo_governance as governance, evo_store, exchange_calendar, strategy_policy
from .scout_eligibility import _original, _require, _time, _unique


def _batches(version):
    rule = version['spec']['rule']
    hold = rule['hold']
    _require(type(hold) is int and 1 <= hold <= 3, '登记持有期异常')
    for stage in strategy_policy.MINIMUM:
        for i, row in enumerate(version[stage], 1):
            _original(row)
            strategy_policy._check_signal(row, stage, i)
            start, end = (date.fromisoformat(row[k]) for k in ('start', 'end'))
            signal = row.get('signal')
            _require(row.get('hold', hold) == hold and hold+1 <= len(row['nav']) <= (end-start).days
                     and row.get('market_missing') == 0 and not row.get('unresolved'), '净值周期或市场对照不完整')
            if signal is None:
                _require(stage == 'training' and row.get('part') == 'history' and row['end'] <= version['cutoff'],
                         '已知后段或登记后未封存样本')
            else:
                _original(signal)
                at = _time(signal['at'])
                sessions = list(exchange_calendar.confirmed_sessions(start, end))
                _require(version['registered'] < row['start'] and at.hour >= 15 and sessions and sessions[0] == start
                         and sessions[-1] == end and len(sessions) == len(row['nav'])+1, '未按事前交易日封存')
                for key in ('universe_at','published_at','adjustment_at','collected_at'):
                    if key in signal:
                        _require(_time(signal[key]) <= at, '使用了封存后可见资料')
            codes = (signal or row)['codes']
            # 登记引擎单边滑点 0.10%，三倍滑点比常规往返多扣 0.40 个百分点。
            stressed = (row['nav'][-1]-1)*100 - .40*row['filled']/len(codes)
            _require(isclose(row['stress'], stressed, rel_tol=0, abs_tol=.00000051)
                     and (row['filled'] or all(v == 1 for v in row['nav'])), '压力成本或未成交留现不符')
        stats = governance._summary(version[stage])
        _require(all(isfinite(stats[k]) for k in ('net','base','market','stress','trimmed','drawdown')),
                 '复利或去顶结果无效')


def _transition(prior, row, entry, when):
    pending = prior['pending']
    for stage in strategy_policy.MINIMUM:
        old, new = prior[stage], row[stage]
        _require(new[:len(old)] == old, '已结算批次被替换或删除')
        if len(new) == len(old):
            continue
        batch = new[-1]
        _require(len(new) == len(old)+1 and pending and pending['stage'] == stage
                 and batch['signal'] == pending and _time(pending['at']) < when
                 and _time(batch['end']+'T15:00:00+08:00') <= when, '首次结算缺原封篮子或时序不符')
        # 晚于退出日的结算可能与下一次锁定同页，须有引擎当页的结算动作。
        if batch['end'] < str(when.date()):
            action = f"{row['spec']['id']} 结算 {pending['day']} 的{pending['label']}样本"
            _require(action in entry['actions'], '延后结算缺当页动作')
        pending = None
    if pending:
        _require(row['pending'] == pending, '待结算篮子被替换或删除')
    elif row['pending']:
        signal = row['pending']
        _require(signal['at'] == entry['at'] and signal['day'] == str(when.date()) and when.hour >= 15
                 and all(not row[k] or row[k][-1]['end'] < signal['day'] for k in strategy_policy.MINIMUM),
                 '篮子未在信号日事前封存')


def _history(book, registration, at, as_of):
    key = registration['version']
    prior = None
    reviewed = limited = active = False
    last = None
    for n, entry in enumerate(book.log, 1):
        when = _time(entry['at'])
        _require(last is None or last <= when, '进化记录倒序')
        last = when
        if as_of and when > as_of:
            break
        page = json.loads((book.folder/f'{n:08}.json').read_bytes(), object_pairs_hook=_unique)
        versions = page['updates']['versions']
        if key not in versions:
            _require(entry.get('version') != key or entry['phase'] not in ('版本管理','独立复核'), '缺版本更新原件')
            continue
        version = versions[key]
        _original(entry)
        _original(version)
        _require(all(registration[k] == version[k] for k in ('version','at','registered','cutoff','owner','origin',
                                                               'engine','criteria','spec','counter')), '登记后版本变化')
        if prior is None:
            initial = [r for r in version['samples'] if r['part']=='history'
                       and governance._valid(r, '', version['cutoff'])]
            _require(_time(version['at']) <= when and not version['independent'] and not version['forward']
                     and not version['pending'] and initial == version['training'], '初始历史与登记页不符')
        else:
            _transition(prior, version, entry, when)
        prior = version
        if entry.get('version') != key:
            continue
        if entry['phase'] == '独立复核':
            request = entry['request']
            review = version['review']
            reviewed = (when <= at and str(when.date()) == review['at'] and entry['via'] == '已配置中转'
                        and entry['model'] == review['reviewer'] and entry['result']['passed'] is True
                        and entry['result']['reason'].strip() == review['reason']
                        and all(request['review'][k] == version[k] for k in ('version','spec','criteria','engine','registered','counter'))
                        and request['review']['samples'] == review['samples'] == governance.evidence(version)
                        and review['evidence'] == request['fingerprint'] == evo_store.digest(
                            {k:v for k,v in request.items() if k != 'fingerprint'}))
            limited = active = False
        elif entry['phase'] == '版本管理':
            _require(when <= at, '凭证后授权状态已变化')
            action = entry['actions'][0].split(' · ')
            _require(action[0] == version['spec']['id'], '授权对象不符')
            active = reviewed and limited and action[1] == '正式研究' and version['active'] is True and version['level']==6
            limited = reviewed and action[1] == '限定研究' and version['limited'] is True and version['level']==5
    _require(active and prior['review'] == review, '缺对应独立审核和两步授权原件')
    return prior


def verify(cert, at, data, *, as_of=None):
    key = cert['revision']
    _require(re.fullmatch('[0-9a-f]{16}', key), '缺进化登记版本')
    registration = json.loads((data/'evolution/registrations'/(key+'.json')).read_bytes(), object_pairs_hook=_unique)
    _original(registration)
    book = evo_store.Book(data_root=data)
    _require(registration['version'] == key, '登记版号不符')
    v = _history(book, registration, at, as_of)
    spec = v['spec']
    engine = evo_store.digest(Path(__file__).with_name('evo_trials.py').read_text('utf8'))
    _require(v['version'] == key == evo_store.digest([spec['rule'],engine,governance.criteria()])[:16]
             and v['engine'] == engine and cert['criteria'] == evo_store.digest(v['criteria'])
             and cert['id'] == spec['id'].lower() and cert['name'] == spec['name'] and cert['owner'] == v['owner']
             and v['cutoff'] <= v['registered'] == str(_time(v['at']).date()) and _time(v['at']) < at,
             '事前登记、版本或执行口径不符')
    pool = spec['rule']['pool']
    groups = {'first':'首板','ladder':'连板','pullback':'回调','breakout':'突破'}
    _require(groups.get(pool) == cert['group'], '策略候选池与凭证分组不符')
    for field, stage in [('history','training'),('holdout','independent'),('forward','forward')]:
        rows, step = v[stage], cert[field]
        _require(isinstance(rows, list) and len(rows) == step['n'] and step['start'] == rows[0]['start']
                 and step['end'] == rows[-1]['end'] and step['report'] == evo_store.digest(rows),
                 field+' 分段原件与凭证不符')
    verdict = governance.assess(v, str(at.date()))
    _require(verdict['level'] == 6 and verdict['reviewed'] and v['level'] == 6, verdict['reason'])
    _require(cert['stress']['report'] == governance.evidence(v) and cert['review']['report'] == evo_store.digest(v['review'])
             and cert['review']['reviewer'] == v['review']['reviewer'], '压力或独立审核原件不符')
    _batches(v)
