"""R2 离线评审。只读进化账本或旧版历史报告，结果只发往标准输出。"""
import argparse
from datetime import date, datetime, timedelta
from decimal import InvalidOperation
import json
from math import isfinite
from pathlib import Path

from . import board, evo_governance as legacy, evo_store, trade_risk


VERSION = 'R2.4'
MINIMUM = {'training': 60, 'independent': 20, 'forward': 20}
RISK_BP = {'single': (50, 150), 'stock': (150, 300), 'portfolio': (200, 500)}
DELAYS = ('5', '10', '15')


def _result(stats, minimum):
    issues = []
    if stats['n'] < minimum:
        issues.append(f"样本不足（{stats['n']}/{minimum}）")
    if stats.get('unresolved'):
        issues.append('有未结算')
    if stats['n']:
        for key, label in [('net', '扣费'), ('stress', '压力'), ('trimmed', '去顶')]:
            if stats.get(key) is None or stats[key] <= 0:
                issues.append(label + '收益缺失或非正')
        for key, label in [('base', '四榜'), ('market', '市场')]:
            if stats.get(key) is None:
                issues.append(label + '对照缺失')
            elif stats.get('net') is not None and stats['net'] <= stats[key]:
                issues.append('未跑赢' + label)
    return dict(minimum=minimum, stats=stats, issues=issues, passed=not issues)


def _check_signal(row, stage, index):
    label = f'{stage} 第{index}批'
    signal = row.get('signal')
    if stage != 'training' or 'signal' in row:
        if not isinstance(signal, dict) or signal.get('stage') != stage or signal.get('day') != row['start']:
            raise ValueError(f'{label} 缺 signal 或封存阶段、日期不符')
        if not isinstance(signal.get('at'), str):
            raise ValueError(f'{label} 缺封存时间')
        at = datetime.fromisoformat(signal['at'])
        if at.utcoffset() != evo_store.BJ.utcoffset(None) or at.date().isoformat() != row['start']:
            raise ValueError(f'{label} 封存时间不符')
        # settle 返回汇总，正式结算批的代码只在封存的 pending（signal）中。
        codes = signal.get('codes')
        if row.get('codes', codes) != codes:
            raise ValueError(f'{label} 代码与封存顺序不符')
    else:
        codes = row.get('codes')
    if (not isinstance(codes, list) or not codes
            or any(not isinstance(c, str) or not c.isascii() or not board.is_main(c) for c in codes)
            or len(set(codes)) != len(codes)):
        raise ValueError(f'{label} 缺代码、重复或非主板')
    if type(row.get('filled')) is not int or not 0 <= row['filled'] <= len(codes):
        raise ValueError(f'{label} 成交只数与篮子不符')


def _visibility(signal, stage, review):
    if not all(signal.get(k) for k in ('universe_at', 'collected_at', 'listing_status', 'adjustment_at')):
        review.add(stage + ' 当时股票池、上市状态或复权凭据不全')
    if not signal:
        return
    at = datetime.fromisoformat(signal['at'])
    for key in ('universe_at', 'published_at', 'adjustment_at', 'collected_at'):
        if key not in signal:
            continue
        try:
            visible = datetime.fromisoformat(signal[key])
            if visible > at:
                review.add(stage + ' 含决策后可见资料')
        except (ValueError, TypeError):
            review.add(stage + ' 资料时刻或时区待核')


def _batches(record, day, hold, review):
    registered = record['registered']
    if not legacy._date(registered) or registered > day:
        raise ValueError('登记日无效或晚于评审日')
    previous = ''
    stages = {}
    for stage, minimum in MINIMUM.items():
        rows = record[stage]
        if not isinstance(rows, list):
            raise ValueError(f'{stage} 需要逐批记录')
        if stage == 'independent':
            previous = max(previous, registered)
        for i, row in enumerate(rows, 1):
            if not legacy._single_batch(row, previous, day):
                raise ValueError(f'{stage} 第{i}批非单批、区间重叠、越界或净值路径与指标不符')
            span = (date.fromisoformat(row['end']) - date.fromisoformat(row['start'])).days
            # hold 从次日建仓后起算，卖不出可顺延。
            if row.get('hold', hold) != hold or not hold + 1 <= len(row['nav']) <= span:
                raise ValueError(f'{stage} 第{i}批周期或净值路径不符')
            _check_signal(row, stage, i)
            _visibility(row.get('signal', {}), stage, review)
            previous = row['end']
        stats = legacy._summary(rows)
        stats['filled'] = sum(r['filled'] for r in rows)
        stats['unfilled_batches'] = sum(r['filled'] == 0 for r in rows)
        stats['market_missing'] = sum(r.get('market_missing', 0) for r in rows)
        stats['marked_locked'] = sum(r.get('marked_locked', 0) for r in rows)
        if rows:
            from statistics import fmean, stdev
            values = [r['net'] for r in rows]
            losses = [v for v in values if v < 0]
            span = min(len(rows), 20)
            occupancy = [r.get('invested_ratio') for r in rows]
            if any(type(v) not in (float, int) or not isfinite(v) or not 0 <= v <= 1 for v in occupancy):
                review.add(stage + ' 资金占用记录待核')
                occupancy = []
            stats.update(loss_count=len(losses), worst_loss=min(losses, default=None),
                         mean_loss=fmean(losses) if losses else None, worst_window_size=span,
                         worst_window=min(fmean(values[i:i+span]) for i in range(len(rows)-span+1)),
                         cash_occupancy=fmean(occupancy) if occupancy else None,
                         entry_allocation=fmean(r['filled'] / len(r.get('signal', r)['codes']) for r in rows))
            if len(rows) > 1:
                from . import paper
                half = paper._t_crit(len(rows)-1, .025) * stdev(values) / len(rows)**.5
                stats['interval95'] = [fmean(values)-half, fmean(values)+half]
        stages[stage] = _result(stats, minimum)
    return stages


def _followup(account, folder, result, day):
    from . import exchange_calendar, quote_followup, scout_eligibility as gate, scout_slots

    trigger = account.get('trigger')
    if not isinstance(trigger, dict) or not all(trigger.get(k) for k in ('day', 'code', 'received')):
        result['issues'].append('缺触发日期、代码或首次接收时刻')
        return
    if (not legacy._date(trigger['day']) or trigger['day'] != Path(folder).name
            or (day and trigger['day'] > day) or account.get('code') != trigger['code']
            or exchange_calendar.is_session(date.fromisoformat(trigger['day'])) is not True):
        result['issues'].append('触发日期、交易日或计划代码待核')
        return
    try:
        replay = quote_followup.replay(folder)
    except (*gate.BAD, InvalidOperation):
        result['issues'].append('延迟采样原件缺失或无法复算')
        return
    rows = [r for r in replay['full_delay_rows'] if r['code'] == trigger['code'] and r['received'] == trigger['received']
            and all(trigger[k] == r[k] for k in ('at', 'on') if k in trigger)]
    if not rows:
        result['issues'].append('未匹配同股首次触发事件')
        return
    received = datetime.fromisoformat(f"{replay['day']}T{trigger['received']}+08:00")
    result['trigger'] = dict(day=replay['day'], **{k: rows[0][k] for k in ('code', 'at', 'received', 'on')})
    for row in rows:
        delay = str(row['delay'])
        details = dict(target_minute=row['target_minute'], minute=row['minute'], route=row['route'],
                       elapsed_seconds=row.get('elapsed_seconds'))
        result['observations'][delay] = details
        if not row['usable'] or not row['has_ask']:
            result['delays'][delay] = '待核，' + row['status']
            continue
        raw = row['quote']
        target = received + timedelta(minutes=row['delay'])
        try:
            gate._original(raw)
            end = min(target + timedelta(minutes=1), gate._window(target))
            quote = scout_slots._quote(raw, target, end, end)
        except (*gate.BAD, InvalidOperation):
            quote = None
        if (not quote or quote['status'] != 'ok' or raw.get('code', row['code']) != row['code']):
            result['delays'][delay] = '待核，交易时段、价格限制或盘口信息不足'
            continue
        price, depth = quote['ask'], quote['shares']
        details.update(quote_at=raw['quote_at'], collected_at=raw['collected_at'], price=price, depth=depth)
        if price <= account['stop']:
            result['delays'][delay] = '待核，卖一已到或低于保护价'
        elif price > account['price'] or depth < account['qty']:
            result['delays'][delay] = '卖一超限价或可见量不足'
        else:
            gross = price * account['qty']
            details['required'] = gross + trade_risk._fee(gross)
            result['delays'][delay] = '卖一未超限价且可见量覆盖计划，成交待核'


def account_fit(account, *, followup=None, day=None):
    """按输入的一笔计划核算，金额和股价用分，风险比例用基点。"""
    result = dict(status='待核', delays={k: '待核，缺分钟证据' for k in DELAYS}, observations={},
                  clock='雷达首次接收到腾讯报价的秒差，手机送达与实际成交未知',
                  pause_pct=None, target_pct=10, issues=[])
    issues = result['issues']
    if account is None:
        issues.append('未提供账户和计划，无法确认本金、可用资金及三层风险')
        return result
    a = account
    fields = ('capital', 'equity', 'peak', 'cash', 'available', 'price', 'qty', 'stop',
              'stock_risk', 'portfolio_risk')
    if any(type(a.get(k)) is not int or a[k] < 0 for k in fields):
        raise ValueError('账户金额、价格、股数和已有风险须为非负整数')
    if (not a['capital'] or not a['equity'] or a['peak'] < max(a['capital'], a['equity'])
            or a['cash'] > a['equity'] or not 0 < a['stop'] < a['price'] or not a['qty']
            or a['stock_risk'] > a['portfolio_risk'] or type(a.get('paused')) is not bool):
        raise ValueError('本金、净值、峰值、计划、已有风险或暂停状态不符')
    limits = a['limits_bp']
    if any(type(limits.get(k)) is not int or not low <= limits[k] <= high
           for k, (low, high) in RISK_BP.items()):
        raise ValueError('三层预算超出已约定范围或缺失')
    loss = a['peak'] - a['equity']
    paused = a['paused'] and a.get('manual_resume') is not True
    if paused:
        issues.append('账户已设置暂停新增风险')
    if a['qty'] % 100:
        issues.append('计划数量不足整手或含零股')
    gross = a['qty'] * a['price']
    exit_value = a['qty'] * a['stop']
    buy_fee = trade_risk._fee(gross)
    sell_fee = trade_risk._fee(exit_value, True)
    spendable = min(a['cash'], a['available'])
    if gross + buy_fee > spendable:
        issues.append('含买入费用超过实际可用资金')
    risk = gross + buy_fee - exit_value + sell_fee
    used = dict(single=risk, stock=risk + a['stock_risk'], portfolio=risk + a['portfolio_risk'])
    budgets = {k: a['equity'] * limits[k] // 10000 for k in RISK_BP}
    for k, label in [('single', '单笔'), ('stock', '单股累计'), ('portfolio', '组合')]:
        if used[k] > budgets[k]:
            issues.append(label + '风险超预算')
    status = '暂停' if paused else '不适配' if issues else '执行待核'
    if followup is not None:
        _followup(a, followup, result, day)
    elif a.get('delays'):
        result['estimates'] = {}
        for delay in DELAYS:
            quote = a['delays'].get(delay)
            if not isinstance(quote, dict):
                continue
            if quote.get('tradable') is False:
                result['estimates'][delay] = '手填试算，假设不可交易'
            elif (quote.get('tradable') is True and type(quote.get('price')) is int and quote['price'] > 0
                  and type(quote.get('depth')) is int and quote['depth'] >= 0):
                result['estimates'][delay] = ('手填试算，超价或深度不足' if quote['price'] > a['price'] or quote['depth'] < a['qty']
                                              else '手填试算，未超价且数量足够')
    if all('required' in result['observations'].get(k, {}) for k in DELAYS):
        if status == '执行待核':
            status = '限价预算内，成交待核'
    else:
        issues.append('5/10/15 分钟卖一证据不足或不符合计划')
    result.update(status=status, capital=a['capital'], available=spendable, required=gross + buy_fee,
                  stop=a['stop'], stop_pct=100 * (a['price'] - a['stop']) / a['price'],
                  estimated_loss_at_stop=risk,
                  assumption='按限价买入并在保护价全部卖出估算，含双向费用。T+1 当天不能卖出，跳空或跌停可能导致超额损失或无法成交。',
                  buy_fee=buy_fee, sell_fee=sell_fee, used=used, budgets=budgets, paused=paused,
                  drawdown=100 * loss / a['peak'], beyond_target=loss * 100 > 10 * a['peak'])
    return result


def assess(record, day, *, account=None, followup=None, attempted_versions=None):
    """单个进化版本或带 version 的 evo-history 策略汇总。保留旧判定，永不发放资格。"""
    if not legacy._date(day) or not legacy._text(record.get('version')):
        raise ValueError('需要评审日期和策略版本')
    archive = 'training' not in record and 'history' in record and 'holdout' in record
    rule = record['rule'] if archive else record['spec']['rule']
    hold = rule['hold']
    if type(hold) is not int or hold < 1:
        raise ValueError('周期须为正整数交易日')
    old = {k: record[k] for k in ('level', 'reason', 'criteria', 'active', 'paused', 'retired') if k in record}
    alerts = []
    gaps = set()
    latest = None
    if archive:
        old['gates'] = {k: record[k]['gate'] for k in ('history', 'holdout')}
        stages = {}
        previous = ''
        for key, minimum in [('history', 60), ('holdout', 20)]:
            stats = record[key].copy()
            stats['unfilled_batches'] = stats['n'] - stats['active'] if 'active' in stats else None
            if stats['n']:
                if not (legacy._date(stats['start']) and legacy._date(stats['end'])
                        and previous < stats['start'] <= stats['end'] <= day):
                    raise ValueError('历史汇总日期重叠或越界')
                previous = stats['end']
            stages[key] = _result(stats, minimum)
        alerts.append('仅有已知历史汇总，后段不计独立样本，缺逐批前向记录')
    else:
        stages = _batches(record, day, hold, gaps)
        if record.get('retired') or record.get('paused') or record.get('level') in (7, 8):
            alerts.append('原版本已暂停、降级或退役')
        if record.get('pending'):
            alerts.append('有待结算批次')
        if record.get('gaps') or any(s['stats']['market_missing'] for s in stages.values()):
            alerts.append('存在资料或市场对照缺口')
        if record['forward']:
            last = record['forward'][-1]
            latest = {k: last[k] for k in ('start', 'end', 'net', 'stress', 'base', 'market', 'drawdown')}
            if last['net'] <= max(0, last['base'], last['market']) or last['stress'] <= 0:
                alerts.append('最新批扣费、对照或压力表现转弱，需复核')
        else:
            alerts.append('没有已结算前向样本')
    passed = all(s['passed'] for s in stages.values())
    review = []
    if type(attempted_versions) is not int or attempted_versions < 1:
        review.append('试验总次数待核')
    if archive or not passed:
        review.append('三段证据未齐或未达标')
    if (archive or not passed or not all(k in record for k in ('engine', 'counter'))
            or not legacy.assess(record, day)['reviewed']):
        review.append('独立复核待完成')
    review.extend(sorted(gaps))
    review.extend(alerts)
    return dict(policy=VERSION, version=record['version'], day=day, hold=hold,
                source='evo-history' if archive else 'evolution', original=old,
                digest=evo_store.digest(record), account_digest=evo_store.digest(account) if account else None,
                evidence=dict(stages=stages, passed=passed and not archive, attempted_versions=attempted_versions,
                              review_issues=review, review_ready=not review,
                              scope='仅评审数值门槛，需结合尝试版本数、回撤和成交情况复核',
                              study_fit=stages['history' if archive else 'training']['passed']),
                account=account_fit(account, followup=followup, day=day), health=dict(alerts=alerts, latest=latest,
                                                         status='待复核' if alerts else '未见批次异常'),
                formal=False, reason='离线评审不授予资格，正式启用另需独立复核和本人授权')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, help='单个进化版本 JSON 或 evo-history/results.json，默认只读本机进化账本')
    parser.add_argument('--version', help='只评审指定策略版本')
    parser.add_argument('--day', default=datetime.now(evo_store.BJ).date().isoformat(), help='评审日 YYYY-MM-DD')
    parser.add_argument('--account', type=Path, help='单个版本对应的账户与计划 JSON')
    parser.add_argument('--followup', type=Path, help='配合 --account，指定 R5 盘中原件日期目录')
    args = parser.parse_args(argv)
    if args.followup and not args.account:
        parser.error('--followup 需要 --account')
    try:
        attempted = None
        if args.input:
            data = json.loads(args.input.read_bytes())
            if 'strategies' in data:
                records = {k: dict(row, version=k) for k, row in data['strategies'].items()}
                attempted = len(records)
            else:
                records = {data['version']: data}
        else:
            records = evo_store.Book().versions
            attempted = len(records)
        if args.version:
            records = {args.version: records[args.version]}
        if not records:
            raise ValueError('没有进化版本，请指定 --input 或检查 ASHARE_HOME')
        if args.account and len(records) != 1:
            raise ValueError('一笔计划只能对应一个版本，请指定 --version')
        account = json.loads(args.account.read_bytes()) if args.account else None
        reports = [assess(v, args.day, account=account, followup=args.followup, attempted_versions=attempted)
                   for v in records.values()]
        print(json.dumps(reports, ensure_ascii=False, allow_nan=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.error(f'离线输入无效或版本缺失 {exc}')


if __name__ == '__main__':
    main()
