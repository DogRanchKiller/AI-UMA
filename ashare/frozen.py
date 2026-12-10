"""冻结清单与从下一交易日起的配对记账。"""
import hashlib
import inspect
import json
import math
import sys
from datetime import date, datetime

import numpy as np
import pandas as pd

from . import board, paths, patterns, recap, rules

SECTION = '## 观察对象：保守口径下没通过，冻结后的实际结果'
OBSERVE_NOTE = '观察对象，保守口径下没通过检验'
NO_PASS = '没有通过检验的做法（保守口径：每笔成本 0.3%，低吸要穿价）。冻结的观察对象见 规则.md。'
FIELDS = ['date','id','side','code','source','base','target','cut','status','entry_price','sold','ret','mood','note']
EVALUATION = dict(registered='2026-12-06', start='2026-12-07', window_days=60,
                  min_paired_days=20, min_list_trades=50, trim_best_days=.05,
                  weighting='equal_signal_days', required_positive=['list_day_mean','list_trade_mean',
                  'paired_day_difference','trimmed_list_day_mean','paired_lower_bound'],
                  block_days=5, bootstrap_runs=2000, bootstrap_seed=20261206,
                  one_sided_alpha=.05, comparisons=3, correction='bonferroni', wait_for_all_settled=True)

AMENDMENT = dict(registered='2026-12-07', max_window_days=200,
                 reason='历史上 60 天中位只有 11 个配对日；20 个配对日时，5 天一块的自助下界假通过约 8%。',
                 stop='每条都达到原登记的配对日和名单成交门槛才停收，不看收益',
                 sample='仅配对日；包括重建记录；仅有行情的日子只占窗口名额',
                 lower_bound='mean(diff) - t(1 - one_sided_alpha/comparisons, n-1) * std(diff, ddof=1)/sqrt(n)',
                 trim='去掉 list_day.rank(ascending=False, pct=True) <= trim_best_days 的日子',
                 historical_paired_days=11, historical_window_days=112, block_false_pass=.08, historical_edge=.006)

METRICS = {'list_day_mean': '名单日均', 'list_trade_mean': '名单按笔平均', 'paired_day_difference': '同日差',
           'trimmed_list_day_mean': '去掉最好交易日后的名单日均', 'paired_lower_bound': '同日差下界'}


def evaluation(spec):
    ev = spec.get('evaluation', {})
    if ev.get('registered') != '2026-12-06':
        return ev
    path = paths.DATA/'frozen_impl.json'
    amendment = json.loads(path.read_text(encoding='utf-8'))['amendment'] if path.is_file() else AMENDMENT
    return {**ev, **amendment, 'original_registered': ev['registered']}


def t_quantile(p, df):
    """正整数自由度的 Student t 分位数。令 t = sqrt(df) * tan(x)，密度正比于 cos(x) ** (df-1)。"""
    if not 0 < p < 1 or df < 1 or int(df) != df:
        raise ValueError('需要 0 < p < 1，且自由度为正整数')
    if p == .5:
        return 0.
    power = int(df) - 1

    def integral(x):
        # 从 0 到 x 的 cos 幂积分，用分部积分从 0 次或 1 次递推。
        sine, cosine = math.sin(x), math.cos(x)
        value = sine if power % 2 else x
        for k in range(2 + power % 2, power + 1, 2):
            value = (sine * cosine**(k-1) + (k-1)*value) / k
        return value

    lo, hi = 0., math.pi/2
    target = abs(2*p - 1) * integral(hi)
    for _ in range(55):
        mid = (lo + hi)/2
        if integral(mid) < target:
            lo = mid
        else:
            hi = mid
    return math.copysign(math.sqrt(df)*math.tan((lo+hi)/2), p-.5)


def _paired_sample(table, ident):
    sub = table[table.id == ident]
    done = sub[sub.status == '已结算']
    daily = done.groupby(['date', 'side']).ret.mean().unstack().reindex(columns=['list', 'all'])
    pending = sub.status.isin(['持有', '待触发'])
    pair = daily[~daily.index.isin(sub.loc[pending, 'date'])].dropna()
    own = done.loc[(done.side == 'list') & done.date.isin(pair.index), 'ret']
    return pair, own


def _enough(sample, ev):
    pair, own = sample
    return len(pair) >= ev['min_paired_days'] and len(own) >= ev['min_list_trades']


def _calendar_dates(table, ev):
    dates = table.loc[(table.side == 'calendar') & (table.date >= ev['start']), 'date']
    return sorted(dates.unique())[:ev['max_window_days']]


def verdict(spec, table):
    ev = evaluation(spec)
    if 'max_window_days' not in ev:
        return {}
    dates = _calendar_dates(table, ev)
    table = table[table.date.isin(dates)]
    samples = {r['id']: _paired_sample(table, r['id']) for r in spec['rules']}
    closed = len(dates) >= ev['max_window_days'] or all(_enough(s, ev) for s in samples.values())
    pending = table.status.isin(['持有', '待触发']).any()
    results = {}
    for ident, (pair, own) in samples.items():
        diff = pair['list'] - pair['all']
        n = len(pair)
        lower = float('nan')
        if n >= 2:
            critical = t_quantile(1 - ev['one_sided_alpha']/ev['comparisons'], n-1)
            lower = diff.mean() - critical * diff.std(ddof=1) / math.sqrt(n)
        by_day = pair['list']
        trimmed = by_day[by_day.rank(ascending=False, pct=True) > ev['trim_best_days']]
        result = dict(n_pair=n, n_trades=len(own), list_day_mean=by_day.mean(), list_trade_mean=own.mean(),
                      paired_day_difference=diff.mean(), trimmed_list_day_mean=trimmed.mean(), paired_lower_bound=lower)
        failed = []
        if not closed:
            status = '收集中'
        elif pending:
            status = '等结算'
        elif not _enough(samples[ident], ev):
            status = '样本不足'
        else:
            failed = [key for key in ev['required_positive'] if not result[key] > 0]
            status = '不通过' if failed else '通过'
        results[ident] = dict(result, status=status, failed=failed)
    return results


# 冻结以后用户同意过的计算改动。规则页仍照实列出指纹变了的函数，这里只补上原因。
# 键是函数名，值是 (同意时的源码指纹, 原因)：之后这个函数再改，指纹对不上，就不再算「经用户同意」。
APPROVED_CHANGES = {
    'patterns.outcomes': ('81b75c8fc57c2c2f',
                          '12-10 改，恰好跌到 -7% 时浮点比较不触发止损（10 × 0.93 比 9.30 小一点点），改成触发'),
    'rules.sell': ('05d83552f36744a3', '12-10 改，同上，恰好碰到止损价也算止损'),
}


def _fingerprint():
    code, constants = {}, {}
    for module, functions, names in [
        (rules, 'prepare forward buy sell dip_levels', 'DIP DIP_THROUGH CURRENT TRIM'),
        (patterns, 'features signals outcomes', 'COST STOP MAX_HOLD MIN_BARS'),
        (recap, 'mood', 'MOOD_STRONG MOOD_WEAK'), (board, 'limit_up is_main tradable_name', 'LIMIT'),
        (sys.modules[__name__], '_signals update verdict t_quantile _paired_sample _enough _calendar_dates evaluation', '')
    ]:
        prefix = module.__name__.split('.')[-1] + '.'
        for name in functions.split():
            source = inspect.getsource(getattr(module, name)).encode('utf-8')
            code[prefix+name] = hashlib.sha256(source).hexdigest()[:16]
        for name in names.split():
            constants[prefix+name] = getattr(module, name)
    # 元组与 Decimal 在内存中也转为和落盘一致的表示，避免读回后误报变化。
    return dict(code=code, constants=json.loads(json.dumps(constants, default=str)))


def load():
    path = paths.DATA / 'frozen_rules.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}


def freeze(result, through):
    path = paths.DATA / 'frozen_rules.json'
    ledger = paths.DATA / 'frozen_track.csv'
    if not ledger.exists():
        pd.DataFrame(columns=FIELDS).to_csv(ledger,index=False,encoding='utf-8-sig')
    if path.exists():
        spec = load()
        if spec['date'] == EVALUATION['registered'] and 'evaluation' not in spec:
            from .daily import _write_text
            spec['evaluation'] = EVALUATION.copy()
            _write_text(json.dumps(spec, ensure_ascii=False, indent=2, allow_nan=False), path)
        return spec
    rows = json.loads(result[result.stable].to_json(orient='records', force_ascii=False))
    for i, r in enumerate(rows, 1):
        r['id'] = i
        r['status'] = 'passed'
    spec = dict(date=date.today().isoformat(), history_through=through, cost=patterns.COST,
                dip=rules.DIP, through=rules.DIP_THROUGH, sample=rules.SAMPLE_ALL, seed=0, rules=rows)
    if spec['date'] == EVALUATION['registered']:
        spec['evaluation'] = EVALUATION.copy()
    with path.open('x', encoding='utf-8') as out:
        json.dump(spec, out, ensure_ascii=False, indent=2, allow_nan=False)
    return spec


def matches(rule, setup, mood, boards=0):
    if setup != rule['setup'] and not (setup == 'ladder' and rule['setup'] == 'top' and boards == 'top'):
        return False
    return rule['kind'] == 'all' or (rule['kind'] == 'mood' and rule['cond'] == mood)


def trigger(spec, setup, mood, close, boards=0):
    rows = [r for r in spec.get('rules', []) if matches(r, setup, mood, boards)]
    if not rows or close is None or not pd.notna(close):
        return None
    groups = {}
    for r in rows:
        groups.setdefault((r['setup'], r['cond'], r['entry'], r['exit']), set()).add(abs(r['stop']))
    names = [f'{cond}·{rules.TITLES[s]}，{rules.ENTRIES[e]}，{rules.EXITS[x]}，止损' + '或'.join(f'{v:.0%}' for v in sorted(stops))
             for (s,cond,e,x),stops in groups.items()]
    result = dict(rule='；'.join(names), note='待验证，成本 0.5% 时' + ('有做法仍通过' if any(r.get('cost05_pass') for r in rows) else '不成立'))
    entries = {r['entry'] for r in rows}
    if entries == {'dip'}:
        price, cut, pct, permille = rules.dip_levels(close, spec['dip'], spec['through'])
        result.update(base=float(close), dip_pct=pct, cut_permille=permille, price=float(price), cut=float(cut))
        if all(r.get('status') == 'observe' for r in rows):
            result.update(rule=f"{mood}日{rules.TITLES[setup]}：次日回落 3% 低吸（观察对象）", note=OBSERVE_NOTE)
    elif entries == {'board'}:
        result['price'] = board.limit_up(close)
    return result


def passed_hints(spec, mood, setups=None):
    hints = {}
    for r in spec.get('rules', []):
        key = r['setup']
        if r.get('status') != 'passed' or not matches(r, key, mood):
            continue
        if setups is None or key in setups or (key == 'top' and 'ladder' in setups):
            hints.setdefault(key, []).append(rules.name(r))
    return hints


def _signals(day, f, lists, mood, snap, spec, source, note):
    new = [dict(date=day, id=0, side='calendar', status='已观察', source=source, mood=mood, note=note)]
    last = f[(f.date == day) & (f.n >= patterns.MIN_BARS)]
    eligible = set(last.code[last.code.map(board.is_main)])
    if snap is not None and 'name' in snap:
        eligible &= set(snap.loc[snap.name.map(board.tradable_name),'code'])
    pool = sorted(eligible)
    rng = np.random.default_rng([spec['seed'], int(day.replace('-',''))])
    random = rng.choice(pool, int(len(pool)*spec['sample']), replace=False)
    prices = last.set_index('code').close
    for r in spec['rules']:
        key = r['setup']
        if not matches(r, key, mood):
            continue
        part = lists['ladder'] if key == 'top' else lists[key]
        if key == 'top':
            part = part[part.boards == part.boards.max()]
        for side, codes in [('list', sorted(set(part.code)&eligible)), ('all', random)]:
            for code in codes:
                quote = trigger(dict(spec, rules=[r]), key, mood, prices[code]) or {}
                new.append(dict(date=day,id=r['id'],side=side,code=code,source=source,base=quote.get('base'),
                                target=quote.get('price'),cut=quote.get('cut'),status='待触发'))
    return new


def update(day, f, lists, mood, snap, spec, *, source=None, note=''):
    """day 是名单日；结算总是用传入行情的最新交易日。重建不替换当时发布过的名单。"""
    from .daily import _write_csv
    day = str(day)
    if not spec or day <= spec['date'] or f.empty:
        return
    if source is None:
        source = 'live' if day == date.today().isoformat() else 'rebuilt'
    path = paths.DATA / 'frozen_track.csv'
    old = pd.read_csv(path).reindex(columns=FIELDS) if path.is_file() else pd.DataFrame(columns=FIELDS)
    if (not old.date.astype('string').str.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', na=False).all()
            or not old.side.isin(['calendar', 'list', 'all']).all()):
        raise ValueError('frozen_track.csv 格式不对：date 应为 YYYY-MM-DD，side 应为 calendar、list 或 all；没有改动账本')
    old = old[old.date > spec['date']]
    cutoff = f.date.max()
    observed = set(old.loc[old.side.eq('calendar'), 'date'])
    ev = evaluation(spec)
    window = sorted({*observed, day})
    if 'max_window_days' in ev:
        window = _calendar_dates(old, ev)
        previous = old[old.date.isin(window)]
        if not all(_enough(_paired_sample(previous, r['id']), ev) for r in spec['rules']):
            window = sorted(d for d in observed.union(f.date.unique()) if d >= ev['start'])[:ev['max_window_days']]
    elif ev:
        window = sorted(d for d in observed.union(f.date.unique()) if d >= ev['start'])[:ev['window_days']]
    old = old[old.date.isin(window)]
    # 即使漏跑了复盘，该市场交易日也占一个窗口名额；日后允许补做该日名单。
    new = [dict(date=d, id=0, side='calendar', status='仅有行情', source='rebuilt')
           for d in window if d not in observed and d != day]
    keep_live = source == 'rebuilt' and ((old.date == day) & old.source.eq('live')).any()
    if day in window and not keep_live:
        old = old[old.date != day]
        new.extend(_signals(day, f, lists, mood, snap, spec, source, note))
    table = pd.concat([old,pd.DataFrame(new)],ignore_index=True).reindex(columns=FIELDS)
    table['sold'] = table.sold.astype('string')
    pending = table[(table.side != 'calendar') & (table.date < cutoff)]
    # f 只留最近 120 个交易日，信号日排到第 MIN_BARS 天之前时滚动指标不全：已结算、未触发的行不再重算。
    dates = sorted(f.date.unique())
    pending = pending[(pending.date >= dates[min(patterns.MIN_BARS, len(dates)-1)]) | ~pending.status.isin(['已结算','未触发'])]
    if len(pending):
        # 对涉及的股票取其日线，保留原市场序号（停牌不能错作次日）。
        hist = f[f.code.isin(pending.code)].copy().reset_index(drop=True)
        rules.prepare(hist)
        index = pd.Series(hist.index, index=pd.MultiIndex.from_arrays([hist.date,hist.code]))
        by_id = {r['id']:r for r in spec['rules']}
        for ident, group in pending.groupby('id'):
            r = by_id[ident]
            loc = index.reindex(pd.MultiIndex.from_frame(group[['date','code']])).dropna().astype(int)
            if loc.empty:
                continue
            ix = group.index[group.set_index(['date','code']).index.isin(loc.index)]
            rows = loc.to_numpy(); m = rules.forward(hist, rows)
            b, px = rules.buy(m,r['entry'],dip=spec['dip'],through=spec['through'])
            if r['entry'] == 'dip':
                base = np.where(m['next_day'], m['next_preclose'], np.nan)
                price, cut, _, _ = rules.dip_levels(base, spec['dip'], spec['through'])
                table.loc[ix, ['base','target','cut']] = np.column_stack((base,price,cut))
            if (r['entry'],r['exit'],r['stop']) == rules.CURRENT:
                ledger = patterns.outcomes(hist, rows)
                ret, hold = ledger.rule.to_numpy(), ledger.hold.to_numpy()
            else:
                ret, hold = rules.sell(m,b,px,r['exit'],r['stop'])
            done = np.isfinite(ret) & np.isfinite(hold)
            table.loc[ix,'status'] = np.select([done,np.isfinite(px)],['已结算','持有'],'未触发')
            table.loc[ix,'entry_price'] = px / hist.adj.to_numpy()[np.minimum(rows+b,len(hist)-1)]
            table.loc[ix,'ret'] = ret + patterns.COST - spec['cost']
            table.loc[ix,'sold'] = pd.NA
            table.loc[ix[done],'sold'] = hist.date.to_numpy()[rows[done]+b+hold[done].astype(int)]
    impl = paths.DATA/'frozen_impl.json'
    if 'original_registered' in ev and window and not impl.exists():
        record = dict(written_at=datetime.now().isoformat(), amendment=AMENDMENT, **_fingerprint())
        with impl.open('x', encoding='utf-8') as out:
            json.dump(record, out, ensure_ascii=False, indent=2, allow_nan=False)
    _write_csv(table,path)
    write_section(spec)


def write_section(spec):
    from .daily import _write_text
    path = paths.REPORTS / '规则.md'
    if not path.exists():
        return
    csv = paths.DATA / 'frozen_track.csv'
    table = pd.read_csv(csv) if csv.is_file() else pd.DataFrame(columns=FIELDS)
    table = table[table.date > spec['date']]
    ev = evaluation(spec)
    title = SECTION if any(r.get('status') == 'observe' for r in spec['rules']) else '## 冻结后的实际结果'
    lines = [title, '']
    impl = paths.DATA/'frozen_impl.json'
    if impl.is_file() and 'original_registered' in ev:
        recorded = json.loads(impl.read_text(encoding='utf-8'))
        changed = []
        for group, current in _fingerprint().items():
            original = recorded[group]
            changed.extend(k for k in sorted(current.keys() | original.keys()) if current.get(k) != original.get(k))
        if changed:
            lines.extend(['冻结后这些计算改过：' + '、'.join(changed) + '（冻结时的指纹见 data/frozen_impl.json）', ''])
            code = _fingerprint()['code']
            known = [f'{k}：{APPROVED_CHANGES[k][1]}' for k in changed
                     if k in APPROVED_CHANGES and code.get(k) == APPROVED_CHANGES[k][0]]
            if known:
                lines.extend(['其中经用户同意的改动：' + '；'.join(known) + '。没写原因的是没登记过的改动（或同意以后又改过）。', ''])
    lines.append(f"{spec['date']} 冻结 {len(spec['rules'])} 条。以后体检沿用此清单，换清单需手动删除 data/frozen_rules.json 重新冻结。")
    if 'original_registered' in ev:
        days = len(_calendar_dates(table, ev))
        need_days, need_trades = ev['min_paired_days'], ev['min_list_trades']
        alpha, comparisons = ev['one_sided_alpha'], ev['comparisons']
        lines.extend([
            f"已观察 {days} 个交易日。从 {ev['start']} 起记信号；每条都凑够 {need_days} 个配对日（名单和同日随机都有已结算成交的日子）和 {need_trades} 笔名单成交后，不再收新信号，最长 {ev['max_window_days']} 个市场交易日。收齐后等全部结算再评。",
            f"{ev['original_registered']} 原登记只看前 {ev['window_days']} 个交易日。按 2019 年以来的历史，这段时间中位只有 {ev['historical_paired_days']} 个配对日，几乎都评不出来。{ev['registered']} 在第一笔样本外成交前追加登记：停不停只看样本数，不看收益。按历史，凑够中位要 {ev['historical_window_days']} 个市场交易日。",
            f"挂价用次日参考昨收，挂价与穿价分别取整到分，每笔扣 {spec['cost']:.1%}。只用配对日，重建记录也算；仅有行情的日子只占窗口名额。一天内先平均，再对天等权。名单日均、名单按笔平均、名单减同日随机的日均差、去掉名单最好 {ev['trim_best_days']:.0%} 交易日后的日均都须大于零。",
            f"同日差的单侧下界也须大于零：均值减去 t 分布的 1 − {alpha} / {comparisons} 分位数乘标准误，自由度为配对日数减一。{alpha} / {comparisons} 是对 {comparisons} 条做法一起比较的校正。原登记按连续 {ev['block_days']} 天一块重复抽样，约 {need_days} 个配对日时，没有优势的做法也有约 {ev['block_false_pass']:.0%} 会过这道下界，所以改用 t 下界。样本够且全部满足才通过。",
            f"这次评估只能看出很大的差别。即使真有样本内那样每天约 +{ev['historical_edge']:.1%} 的优势，多半也会判「不通过」；「通过」也只说明这一段时间的结果。", '',
            '| 冻结做法 | 配对日 | 名单笔数 | 名单日均 | 相对同日随机 | 进度 |', '|---|---:|---:|---:|---:|---|'])
        results = verdict(spec, table)
        for r in spec['rules']:
            row = results[r['id']]
            progress = row['status']
            if progress == '收集中':
                progress += f"（配对日 {row['n_pair']} / {need_days}，名单 {row['n_trades']} / {need_trades} 笔）"
            elif row['failed']:
                progress += '（' + '、'.join(METRICS[k] for k in row['failed']) + '未过零）'
            lines.append(f"| {rules.TITLES[r['setup']]}·{r['cond']}，{rules.name(r)} | {row['n_pair']} | {row['n_trades']} | {rules._p(row['list_day_mean']*100)} | {rules._p(row['paired_day_difference']*100)} | {progress} |")
    else:
        lines.extend(_original_section(spec, table, ev or EVALUATION))
    text = path.read_text(encoding='utf-8').split(SECTION)[0].split('## 冻结后的实际结果')[0].rstrip()
    _write_text(text+'\n\n'+'\n'.join(lines)+'\n',path)


def _original_section(spec, table, ev):
    dates = sorted(table.loc[table.side == 'calendar','date'].unique())[:ev['window_days']]
    table = table[table.date.isin(dates)]
    days = len(dates)
    lines = [f"已观察 {days} 个交易日（共 {ev['window_days']}）。从 {ev['start']} 起只取前 {ev['window_days']} 个市场交易日的信号，之后不再补入新信号；窗口内全部结算后再评。",
             f"{ev['registered']} 登记：每条单独评，至少 {ev['min_paired_days']} 个名单与随机都有已结算成交的配对日、{ev['min_list_trades']} 笔已结算名单成交。",
             f"挂价用次日参考昨收，挂价与穿价分别取整到分，每笔扣 {spec['cost']:.1%}。一天内先平均，再对天等权。名单日均、按笔平均、名单减同日随机的日均差、去掉名单最好 {ev['trim_best_days']:.0%} 交易日的日均都须大于零。",
             f"同日差还要按交易日连续 {ev['block_days']} 天为一块，重复抽样 {ev['bootstrap_runs']} 次（种子 {ev['bootstrap_seed']}）。单侧下界取 {ev['one_sided_alpha']} / {ev['comparisons']} 分位数（三条一起比较的校正），也须大于零。样本够且全部满足才通过。", '',
             '| 冻结做法 | 名单已结算笔数 | 名单日均 | 配对日 | 相对同日随机 | 进度 |', '|---|---:|---:|---:|---:|---|']
    for r in spec['rules']:
        own = table[(table.id == r['id']) & (table.status == '已结算') & (table.side == 'list')]
        pair, _ = _paired_sample(table, r['id'])
        progress = '样本不足' if len(pair) < ev['min_paired_days'] or len(own) < ev['min_list_trades'] else '已到样本门槛，待评估'
        lines.append(f"| {rules.TITLES[r['setup']]}·{r['cond']}，{rules.name(r)} | {len(own)} | {rules._p(own.groupby('date').ret.mean().mean()*100)} | {len(pair)} | {rules._p((pair['list']-pair['all']).mean()*100)} | {progress} |")
    return lines
