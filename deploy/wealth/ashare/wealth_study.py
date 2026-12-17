"""隔离研究。每个机会使用独立的两万元模拟账户，金额分，不向正式账户传递动作。"""
from collections import Counter
from math import ceil, isfinite
from statistics import fmean

import numpy as np

from . import board, wealth_market


def snapshot(rows, code, at):
    raw = rows.get(code)
    row, issues = wealth_market.quote(raw, at)
    if not row:
        return dict(issue='、'.join(issues))
    if not board.is_main(code) or not board.tradable_name(raw.get('name') or ''):
        return dict(issue='身份不符')
    result = dict(price=round(row['price']*100), received=row['collected_at'])
    if all(type(raw.get(k)) in (float, int) and isfinite(raw[k]) and raw[k] > 0
           for k in ('ask', 'limit_up')):
        result.update(ask=round(raw['ask']*100), upper=round(raw['limit_up']*100))
    size = raw.get('ask_volume')
    if type(size) in (float, int) and isfinite(size) and size >= 0:
        result['lots'] = size
    return result


def fees(amount, sale):
    commission = max(500, (amount*25+50000)//100000)
    transfer = (amount+50000)//100000
    return commission + transfer + ((amount+1000)//2000 if sale else 0)


def trade(anchor, quote, cap_bp, exit_open, *, reserved=0):
    if quote is None:
        return dict(status='错过', net=0, stress=0)
    if not anchor or 'ask' not in quote or 'lots' not in quote:
        return dict(status='缺档', net=None, stress=None)
    buy = quote['ask']+1
    if buy*10000 > anchor*(10000+cap_bp) or buy >= quote['upper'] or quote['lots'] < 1:
        return dict(status='不可成交', net=0, stress=0)
    amount = buy*100
    debit = amount+fees(amount, False)
    if debit+reserved > 2000000:
        return dict(status='占款不足', net=0, stress=0)
    if not exit_open:
        return dict(status='退出待核', buy=buy, debit=debit, net=None, stress=None)
    proceeds = (exit_open-1)*100
    costs = fees(amount, False)+fees(proceeds, True)
    return dict(status='模拟结算', buy=buy, debit=debit, turnover=amount+proceeds,
                net=proceeds-amount-costs, stress=proceeds-amount-2*costs)


def compare(cases, lag):
    rows = [r for r in cases if r['lag']==lag]
    out = {}
    for name in ('tight','base'):
        results = [r[name] for r in rows]
        filled = [v for v in results if 'buy' in v]
        settled = [v for v in filled if v['net'] is not None]
        out[name] = dict(status=dict(Counter(v['status'] for v in results)),
                         fill=len(filled)/len(rows) if rows else None,
                         average_debit=fmean(v['debit'] for v in filled) if filled else None,
                         average_net=fmean(v['net'] for v in settled) if settled else None,
                         turnover=sum(v['turnover'] for v in settled))
    pairs = [r for r in rows if r['tight']['net'] is not None and r['base']['net'] is not None]
    for field in ('net','stress'):
        diffs = [r['tight'][field]-r['base'][field] for r in pairs]
        out[field] = fmean(diffs) if diffs else None
    return dict(out, n=len(rows), pairs=len(pairs))


def interval(daily, attempts):
    """输入按交易日排序的配对差，连续五日成块，尝试数做 Bonferroni 校正。"""
    if len(daily)<10:
        return None
    blocks = np.lib.stride_tricks.sliding_window_view(np.array(daily), 5)
    rng = np.random.default_rng(1217)
    idx = rng.integers(len(blocks), size=(4000, ceil(len(daily)/5)))
    means = blocks[idx].reshape(4000,-1)[:,:len(daily)].mean(axis=1)
    tail = .025/attempts
    return np.quantile(means, [tail,1-tail]).tolist()


def review(samples, attempts, minimum):
    """短期方法按日期取唯一封存批次。重叠区间只取首个，达到下限也只送审。"""
    dated = {}
    for row in samples:
        if not row['eligible']:
            continue
        day = row['day']
        if day in dated and dated[day]!=row:
            raise ValueError('同日存在冲突版本')
        dated[day] = row
    units, last = [], ''
    for day,row in sorted(dated.items()):
        if not row['exit'] or row['exit']<=day or day<=last:
            continue
        if not all(type(row[k]) in (int,float) and isfinite(row[k]) for k in ('net','stress')):
            continue
        units.append(row)
        last = row['exit']
    result = dict(days=len(dated), units=len(units), status='观察', reason='未满60日或30个独立到期单元')
    if len(dated)>=60 and len(units)>=30:
        values = [row['net'] for row in units]
        low, high = interval(values,attempts)
        trimmed = sorted(values)[:-ceil(len(values)*.05)]
        result.update(interval=[low,high], trimmed=fmean(trimmed), stress=fmean(r['stress'] for r in units))
        if low<=0 or fmean(values)<minimum or result['stress']<=0 or result['trimmed']<=0:
            result.update(reason='延迟净改善或压力检验未通过')
        else:
            result.update(status='待独立评审', reason='达到建议评审下限')
    return result
