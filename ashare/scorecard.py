"""统一成绩单：只读事前原件与模拟账，不重演下单和结算。"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import fmean, stdev

import pandas as pd

from . import bars, daily_picks, decision_auto, evo_trials, exchange_calendar, paper, paths, patterns, track

BJ = timezone(timedelta(hours=8))
COST = patterns.COST
EXTRA = 4 * evo_trials._SLIP / 100
DAY = '????-??-??'
ACCOUNTS = ('A1', 'A2', 'D1')
LISTS = ('规则名单', '四榜', '每日精选')
BAD_INPUT = (OSError, ValueError, KeyError, TypeError, AttributeError, csv.Error, IndexError)


def _hash(path):
    with path.open('rb') as file:
        return hashlib.file_digest(file, 'sha256').hexdigest()


def _name(path):
    return Path(os.path.relpath(path, paths.DATA)).as_posix()


def _inputs():
    """只枚举成绩单使用的原件。两次枚举也能发现中途新来的订单或回执。"""
    data = paths.DATA
    files = set()
    for parent in (data.parent, data.parent.parent):
        if (parent/'handover.json').is_file():
            files.add(parent/'handover.json')
            break
    for pattern in ('bars.csv.gz', 'info.csv', 'frozen_track.csv', f'daily/{DAY}/market.csv',
                    f'daily/{DAY}/picks.csv', f'backup-receipts/{DAY}.json', f'recs/{DAY}.json',
                    f'ai-runs/{DAY}/picks.json', f'decision/D1/plans/{DAY}.json', f'decision/D1/book/{DAY}.json'):
        files.update(data.glob(pattern))
    for root in (data/'paper', data/'paper-a2'):
        for pattern in ('account.json', 'ledger.json', 'settled.csv', 'corrections.csv', f'orders/{DAY}.json',
                        f'orders/{DAY}.receipt.json', f'inputs/{DAY}/*'):
            files.update(root.glob(pattern))
        files.update(root/'drafts'/p.name for p in (root/'orders').glob(DAY+'.json'))
    result = {}
    for path in sorted(files):
        if path.is_file():
            try:
                result[_name(path)] = _hash(path)
            except OSError:
                result[_name(path)] = None
    return result


def _json(path):
    return json.loads(path.read_bytes())


def _csv(path):
    with path.open(encoding='utf-8-sig', newline='') as file:
        return list(csv.DictReader(file))


def _time(stamp):
    t = datetime.fromisoformat(stamp)
    return t if t.tzinfo else t.replace(tzinfo=BJ)


def _seal(source, path, day, version, stamp, *, target=None, invalid='', note='', receipt=None):
    session = exchange_calendar.next_session(date.fromisoformat(day))
    target = target or (str(session) if session else None)
    cutoff = _time(target+'T09:15') if target else None
    evidence = 'internal'
    if not cutoff or (session and target != str(session)):
        invalid = '目标交易日待核'
    elif not stamp or _time(stamp) >= cutoff:
        invalid = invalid or '没有早于目标日 09:15 的封存时间'
    elif receipt and receipt.get('pushed') is True:
        at = receipt.get('at') or receipt.get('local_time')
        if at and _time(at) < cutoff:
            evidence = 'external'
    if source == '四榜' and evidence != 'external':
        invalid = invalid or '没有合格推送回执'
    return dict(source=source, path=_name(path), signal_day=day, target_day=target,
                version=version, sealed=stamp, evidence='none' if invalid else evidence,
                eligible=not invalid, proof='；'.join(x for x in (invalid, note) if x))


def _paper_seal(source, path, record, version, inputs):
    root, day = path.parent.parent, record['order']['signal_day']
    if day != path.stem:
        raise ValueError('订单信号日不符')
    manifest = root/'inputs'/day/'manifest.json'
    draft = root/'drafts'/path.name
    receipt_path = path.with_suffix('.receipt.json')
    receipt = _json(receipt_path) if receipt_path.is_file() else {}
    notes, errors, candidates = [], [], []
    if receipt.get('pushed'):
        notes.append('回执只有提交号，没有内容哈希')
    if not draft.is_file():
        notes.append('草稿未留存，未核')
    elif inputs[_name(draft)] != record['order_sha256']:
        errors.append('草稿摘要不符')
    if not manifest.is_file() or inputs[_name(manifest)] != record['inputs_sha256']:
        errors.append('资料包清单缺失或摘要不符')
    else:
        files = _json(manifest)['files']
        if not {'picks.csv', 'state.json', '复盘.md', 'holdings.csv'} <= files.keys():
            errors.append('资料包清单不完整')
        for name, digest in sorted(files.items()):
            if Path(name).name != name or not digest or inputs.get(_name(manifest.parent/name)) != digest:
                errors.append(f'包内文件缺失或摘要不符：{name}')
        if not errors:
            candidates = list(dict.fromkeys(r['code'] for r in _csv(manifest.parent/'picks.csv')))
    seal = _seal(source, path, day, version, record.get('received_at'), receipt=receipt,
                 note='；'.join(notes), invalid='；'.join(errors))
    if receipt:
        seal.update(receipt=_name(receipt_path), receipt_at=receipt.get('local_time'))
    return seal, candidates


def _portfolio(capital, curve, trades, held, path):
    peak, draw = capital, 0
    for equity in curve.values():
        if equity is not None:
            peak = max(peak, equity)
            draw = min(draw, equity / peak - 1)
    end = next(reversed(curve.values()), capital)
    counts = Counter(t['status'] for t in trades)
    return dict(path=_name(path), capital=capital, equity=end, cumulative=end/capital-1 if end is not None else None,
                max_drawdown=draw if None not in curve.values() else None, curve=curve,
                orders=len(trades), filled=sum(t['filled'] for t in trades), held=held,
                closed=sum(t['pnl'] is not None for t in trades), blocked=counts['买不进'],
                sell_blocked=counts['卖不出'], missing=counts['缺数'])


def _returns(buy, sell, basis, pnl, flags):
    original = pnl / basis if pnl is not None else None
    ex = any('除权' in flag for flag in flags)
    net = sell / buy - 1 - COST if buy and sell and not ex else None
    return dict(original=original, net=net, stress=net-EXTRA if net is not None else None,
                return_reason='除权待核' if ex else '')


def _paper_curve(root, ledger):
    curve = dict(zip(ledger['days'], ledger['agent']['equity'], strict=True))
    if (root/'settled.csv').exists():
        curve.update((r['day'], float(r['equity'])) for r in _csv(root/'settled.csv'))
    if (root/'corrections.csv').exists():
        curve.update((r['day'], float(r['now'])) for r in _csv(root/'corrections.csv'))
    return curve


def _paper_balance(root, source, row):
    ledger = _json(root/'ledger.json')
    account = ledger.get('account') or _json(root/'account.json')
    if account.get('id', source) != source:
        row['reason'] = '账本账户与目录不符'
        return
    if not ledger['days']:
        row.update(status='未结算', reason='尚无结算日')
        return
    day = ledger['days'][-1]
    curve = _paper_curve(root, ledger)
    if (date.fromisoformat(day).isoformat() != day or ledger.get('last_settled', day) != day
            or max(curve) != day):
        row['reason'] = '结算日期与权益记录不符'
        return
    row['day'] = day
    if ledger.get('blocked') or ledger.get('code_changed'):
        row['reason'] = '结算中断' if ledger.get('blocked') else '原规则指纹有变化'
        return
    if ledger['agent'].get('undetermined') or curve[day] is None:
        row['reason'] = '持仓估值待核'
        return
    # 两本 paper 源账按元计，沿用其分位舍入规则。
    return int(paper._money(curve[day])*100), int(paper._money(account['capital'])*100)


def _d1_balance(root, row):
    from . import sim_review

    books = {p.stem: p for p in (root/'book').glob(DAY+'.json')}
    plans = {p.stem: p for p in (root/'plans').glob(DAY+'.json')}
    now = datetime.now(BJ)
    missing = min((d for d in plans.keys() - books.keys() if _time(d+'T15:00') <= now), default=None)
    if missing:
        row.update(day=missing, status='未结算', reason='到期预案缺账页')
        return
    if not books:
        row.update(status='未结算', reason='已有预案，尚未结算' if plans else '暂无预案和账页')
        return
    day = max(books)
    book = _json(books[day])
    if date.fromisoformat(day).isoformat() != day or book['day'] != day:
        row['reason'] = '账页日期与文件名不符'
        return
    row['day'] = day
    if book.get('paused'):
        row.update(status='停采', reason='停采日没有新估值')
        return
    if book.get('planned') or book.get('trades') or day in plans:
        if day not in plans:
            row['reason'] = '缺原封存预案'
            return
        plan = _json(plans[day])
        if not sim_review.seal_ok(plan, plan['day'], date.fromisoformat(day)):
            row['reason'] = '预案目标日、封存时窗或版本不符'
            return
        orders = [(r['code'], r['action'], r['qty']) for r in plan['rows'] if r['qty']]
        if orders != [(t['code'], t['action'], t['qty']) for t in book['trades']]:
            row['reason'] = '预案与账页指令不符'
            return
    if not sim_review.balanced(book, day) or type(book['equity']) is not int:
        row['reason'] = '账页余额或持仓估值待核'
        return
    return book['equity'], decision_auto.CAPITAL


def comparison_accounts(root: Path) -> list[dict]:
    """从指定 data 目录只读各模拟原账。权益为分，累计收益率为小数，日期按账分列。"""
    rows = []
    for source, folder in zip(ACCOUNTS, ('paper', 'paper-a2', 'decision/D1'), strict=True):
        row = dict(account=source, day=None, equity=None, total_return=None, status='待核', reason='')
        rows.append(row)
        try:
            balance = (_d1_balance(root/folder, row) if source == 'D1'
                       else _paper_balance(root/folder, source, row))
            if balance is None:
                continue
            equity, capital = balance
            if equity < 0 or capital <= 0:
                raise ValueError('金额异常')
            row.update(status='已结算', equity=equity, total_return=(equity-capital)/capital)
        except FileNotFoundError:
            row['reason'] = '缺账本或账户资料'
        except BAD_INPUT + (ArithmeticError,):
            row['reason'] = '账本或预案格式异常'
    return rows


def _paper(source, inputs):
    root = paths.DATA/('paper' if source == 'A1' else 'paper-a2')
    account, ledger = _json(root/'account.json'), _json(root/'ledger.json')
    agent = ledger['agent']
    curve = _paper_curve(root, ledger)
    positions = {p['code']: p['last_close'] for p in agent['positions']}
    by_id = {t['leg_id']: t for t in agent['trades']}
    nights, trades = {}, []
    for path in sorted((root/'orders').glob(DAY+'.json')):
        record = _json(path)
        order = record['order']
        seal, candidates = _paper_seal(source, path, record, account['version'], inputs)
        day = seal['signal_day']
        nights[day] = dict(seal=seal, codes=order['top5'], candidates=candidates, empty=order['action']=='none')
        for i, leg in enumerate(order['buys']):
            key, code = f'{day}:{i}', leg['code']
            row = by_id.pop(key, {})
            if row and (row['code'] != code or row['target_day'] != seal['target_day']):
                raise ValueError(f'{key} 委托与账本不符')
            buy, sell = row.get('buy_price'), row.get('sell_price')
            shares, flags = row.get('shares', leg['shares']), row.get('flags', [])
            if not row:
                status, reason = '未结算', '原账尚未结算'
            elif not buy:
                reason = row['status']
                status = '缺数' if '行情' in reason or any('没有行情' in f for f in flags) else '买不进'
                if status == '缺数':
                    reason = '次日没有该股行情'
            elif not sell:
                status, reason = '未结算', '在持'
            else:
                status, reason = '成交', row['sell_reason']
            amount = buy * shares if buy else None
            returns = _returns(buy, sell, amount + row['buy_fee'] if buy else None, row.get('pnl'), flags)
            trades.append(dict(seal, leg_id=key, code=code, action='买入', shares=shares, flags=flags,
                               ledger=_name(root/'ledger.json'), status=status, reason=reason, filled=bool(buy),
                               buy_price=buy, buy_fee=row.get('buy_fee'), sell_price=sell, sell_fee=row.get('sell_fee'),
                               sell_day=row.get('sell_day'), pnl=row.get('pnl'), amount=amount,
                               mark=positions.get(code) if buy and not sell else None, **returns))
    if by_id:
        raise ValueError('成交缺订单：'+'、'.join(by_id))
    portfolio = _portfolio(account['capital'], dict(sorted(curve.items())), trades, len(positions), root/'ledger.json')
    return nights, trades, portfolio, account['start'], _time(account['created_at'])


def _decision():
    root = paths.DATA/'decision'/'D1'
    plans, books = {}, {}
    for path in sorted((root/'plans').glob(DAY+'.json')):
        plan = _json(path)
        if plan['target'] != path.stem:
            raise ValueError('D1 预案目标日不符')
        seal = _seal('D1', path, plan['day'], plan['version'], plan.get('sealed'),
                     target=path.stem, note='原件没有摘要')
        plans[path.stem] = seal, [r for r in plan['rows'] if r['qty']]
    for path in sorted((root/'book').glob(DAY+'.json')):
        book = _json(path)
        if book['day'] != path.stem or (book['trades'] and path.stem not in plans):
            raise ValueError(f'D1 {path.stem} 账页日期或预案缺失')
        books[path.stem] = book
    if not plans and not books:
        raise ValueError('没有预案和账页')
    curve = {d: b['equity']/100 if b['equity'] is not None else None for d, b in books.items() if not b.get('paused')}
    positions = next(reversed(books.values()))['account']['positions'] if books else {}
    nights, trades, entries = {}, [], defaultdict(list)
    for target, (seal, orders) in plans.items():
        day = seal['signal_day']
        codes = []
        nights[day] = dict(seal=seal, codes=codes, empty=not orders)
        page = books.get(target)
        rows = page['trades'] if page else [{} for _ in orders]
        for i, (order, row) in enumerate(zip(orders, rows, strict=True)):
            code, action, qty = order['code'], order['action'], order['qty']
            if row and (row['code'], row['action'], row['qty']) != (code, action, qty):
                raise ValueError(f'D1 {target} 委托与账页不符')
            sell = action in ('减仓', '清仓')
            price = row['price']/100 if 'price' in row else None
            fee = row['fee']/100 if row else None
            pnl = row['realized']/100 if 'realized' in row else None
            reason = row.get('reason', '')
            if not page:
                status, reason = '未结算', '暂无账页'
            elif page.get('paused'):
                status, reason = '缺数', '停采，指令作废'
            elif not price and row.get('opening') is None:
                status, reason = '缺数', '次日没有该股行情'
            elif not price:
                status = '卖不出' if sell else '买不进'
            else:
                status = '成交'
            trade = dict(seal, leg_id=f'{day}:{i}', code=code, shares=qty, action=action,
                         ledger=_name(root/'book'/f'{target}.json'), status=status, reason=reason, filled=bool(price),
                         buy_price=None if sell else price, buy_fee=None if sell else fee,
                         sell_price=price if sell else None, sell_fee=fee if sell else None, pnl=pnl,
                         mark=None, original=None, net=None, stress=None, return_reason='')
            trades.append(trade)
            if not price:
                continue
            if not sell:
                codes.append(code)
                entries[code].append(trade)
                trade.update(status='未结算', reason='在持', mark=positions.get(code, {}).get('mark'))
                if trade['mark'] is not None:
                    trade['mark'] /= 100
                continue
            # 只有一买一卖才有唯一的原账买价；加减仓的账页只记已分摊的成本。
            buys = entries[code]
            basis = price * qty - fee - pnl
            if len(buys) == 1 and buys[0]['shares'] == qty:
                buy = buys[0]
                trade.update(_returns(buy['buy_price'], price, basis, pnl, ()), entry=buy['leg_id'])
            else:
                trade.update(original=pnl/basis, return_reason='加减仓无唯一原账买价')
            if action == '清仓':
                for buy in buys:
                    buy.update(status='成交', reason='已平，收益见卖单 '+trade['leg_id'], mark=None)
                buys.clear()
    account = _portfolio(decision_auto.CAPITAL/100, curve, trades, len(positions), root/'book')
    return nights, trades, account, min(nights or books), None


def _lists(source, inputs):
    pattern = {'规则名单': f'recs/{DAY}.json', '四榜': f'daily/{DAY}/picks.csv',
               '每日精选': f'ai-runs/{DAY}/picks.json'}[source]
    nights = {}
    for path in sorted(paths.DATA.glob(pattern)):
        extra = {}
        if source == '规则名单':
            d = _json(path)
            day = d['day']
            if day != path.stem:
                raise ValueError('规则名单日期不符')
            seal = _seal(source, path, day, d.get('version', '未记录'), d.get('made'), target=d.get('target'),
                         invalid='' if d.get('forward') is True else '不是事前名单', note='原件没有摘要')
            codes = [r['code'] for r in d['items'][:5]]
            extra['no_ladder'] = [r['code'] for r in d['items'] if 'ladder' not in r['lists']][:5]
        elif source == '每日精选':
            d = _json(path)
            day, codes = d['packet']['date'], d['packet']['chosen']
            if day != path.parent.name:
                raise ValueError('每日精选日期不符')
            digest = d.pop('sha256', None)
            seal = _seal(source, path, day, d['rule']['version'], d.get('at'),
                         invalid='精选摘要不符' if digest and digest != daily_picks._seal(d) else '',
                         note='' if digest else '原件没有摘要')
        else:
            day = path.parent.name
            proof = paths.DATA/'backup-receipts'/f'{day}.json'
            receipt = _json(proof) if proof.exists() else {}
            invalid = ''
            if not receipt:
                invalid = '没有备份回执，本机备份仓库另有提交凭据，未纳入'
            elif receipt['day'] != day or receipt['files'].get(_name(path)) != inputs[_name(path)]:
                invalid = '回执日期或原件摘要不符'
            seal = _seal(source, path, day, '四榜', receipt.get('at'), receipt=receipt, invalid=invalid)
            rows = _csv(path)
            codes = [r['code'] for r in rows]
            extra['versions'] = [patterns.PATTERNS[r['list']] for r in rows]
        nights[day] = dict(seal=seal, codes=codes, empty=not codes and source == '每日精选', **extra)
    if not nights:
        raise ValueError('没有原件')
    return nights, [], None, min(nights), None


def _night(source, day, record, created, paused):
    base = dict(source=source, signal_day=day)
    if record:
        base.update(record['seal'], count=len(record['codes']))
    if day in paused:
        status, reason = '停采', '停采登记'
    elif created and created > _time(day+'T19:00'):
        status, reason = '未开户', '开户晚于当晚 19:00 截止时间'
    elif record and record['empty'] and base['eligible']:
        status, reason = '主动空仓', '已封存，不下单'
    elif record and not record['empty'] and (record['codes'] or source in ACCOUNTS):
        status, reason = '有单', '' if base['eligible'] else '只供回看：'+base['proof']
    elif source in ACCOUNTS:
        status, reason = '缺单', '没有有效的封存订单或预案'
    else:
        status, reason = '无名单', '没有名单'
    return dict(base, status=status, reason=reason)


def _outcome(row, f):
    i = row.row
    net = opening = end = None
    reason = row.exit
    if pd.isna(row.buy):
        status, reason = '未结算', '下一交易日还没行情'
    elif row.exit == '次日停牌，买不进':
        status, reason = '缺数', '次日没有该股行情'
    elif not row.buy:
        status = '买不进'
    elif pd.isna(row.rule):
        status, reason = '未结算', '规则尚未卖出'
    else:
        status, net = '成交', row.rule
        opening = float(f.at[i+1, 'open'])
        end = f.at[i+1+int(row.hold), 'date']
    return dict(status=status, reason=reason, net=net, stress=net-EXTRA if net is not None else None,
                opening=opening, exit_day=end)


def _batch(rows):
    counts = Counter(r['status'] for r in rows)
    if counts['未结算']:
        status, value = '未结算', None
    elif counts['成交']:
        status = '成交'
        value = fmean(r['net'] for r in rows if r['status'] == '成交')
    else:
        status, value = ('缺数' if not rows or counts['缺数'] else '买不进'), None
    return dict(status=status, mean=value, counts=dict(counts), partial=bool(counts['缺数']),
                exit_day=max((r['exit_day'] for r in rows if r['exit_day']), default=None))


def _market(f, dates, issues):
    """直接用名单记账的主板过滤、当时名称和全历史出场结果。"""
    info = pd.read_csv(paths.DATA/'info.csv', dtype={'code': str})
    frame = track._baseline(f, sorted(dates), info)
    market = {}
    if not frame.empty:
        last = f.drop_duplicates('code', keep='last').set_index('code')[['date', 'close', 'c']]
        for day, group in frame.groupby('date'):
            rows = [_outcome(x, f) for x in group.itertuples()]
            missing = [f.at[i, 'code'] for i, r in zip(group.row, rows) if r['status'] == '缺数']
            batch = dict(_batch(rows), missing=missing, provisional=0, marks=[])
            market[day] = batch
            pending = batch['counts'].get('未结算', 0)
            if not pending and not missing:
                continue
            # 只对主板随机放行；分母含买不进，收益均值不含买不进和缺数。
            if group.buy.isna().any() or (pending + len(missing)) * 100 > len(rows):
                batch.update(status='未结算', mean=None, exit_day=None)
                continue
            values = [r['net'] for r in rows if r['net'] is not None]
            for i, row in zip(group.row, rows):
                if row['status'] != '未结算':
                    continue
                code = f.at[i, 'code']
                close, opening = float(last.at[code, 'close']), float(f.at[i+1, 'open'])
                batch['marks'].append(dict(code=code, date=last.at[code, 'date'], close=close, opening=opening))
                values.append(float(last.at[code, 'c']) / float(f.at[i+1, 'o']) - 1 - COST)
            batch.update(partial=False, provisional=pending)
            if values:
                end = max([batch['exit_day'] or ''] + [m['date'] for m in batch['marks']])
                batch.update(status='到期', mean=fmean(values), exit_day=end)
    for day in sorted(dates - market.keys()):
        issues.append(f'{day} 主板随机：没有可核的同日对照')
    return market


def _pair(source, day, target, control, left, right):
    if right is None:
        status = '没有事前对照' if control == '规则名单' else '缺数'
    elif '未结算' in (left['status'], right['status']):
        status = '未结算'
    elif left['mean'] is None or right['mean'] is None:
        status = '没有可配对成交'
    else:
        status = '已配对'
    partial = left['partial'] or bool(right and right['partial'])
    paired = status == '已配对'
    return dict(source=source, signal_day=day, target_day=target, control=control, status=status,
                partial=partial, complete=paired and not partial, left=left, right=right,
                diff=left['mean']-right['mean'] if paired else None,
                end=max(left['exit_day'], right['exit_day']) if paired else None)


def _selection(data, f, sources):
    dates = {day for records in sources.values() for day, r in records.items() if r['seal']['eligible'] and r['codes']}
    market = {}
    lookup = {}
    if f is not None:
        try:
            market = _market(f, dates, data['issues'])
        except BAD_INPUT as exc:
            data['issues'].append(f'主板随机：{exc}')
        codes = defaultdict(set)
        for records in sources.values():
            for day, r in records.items():
                for key in ('codes', 'no_ladder', 'candidates'):
                    codes[day].update(r.get(key, []))
        for trade in data['trades']:
            codes[trade['signal_day']].add(trade['code'])
        indices = [i for i, day, code in f.loc[f.date.isin(codes), ['date','code']].itertuples() if code in codes[day]]
        for row in patterns.outcomes(f, indices).itertuples():
            lookup[f.at[row.row, 'date'], f.at[row.row, 'code']] = _outcome(row, f)
    missing = dict(status='缺数', reason='没有信号日行情', net=None, stress=None, opening=None, exit_day=None)
    for source, records in sources.items():
        for day, record in records.items():
            seal = record['seal']
            seats = []
            for i, code in enumerate(record['codes']):
                pick = dict(seal, rank=i+1, code=code, **lookup.get((day, code), missing))
                if source == '四榜':
                    pick['version'] = record['versions'][i]
                seats.append(pick)
            data['picks'].extend(seats)
            if not seal['eligible'] or not seats:
                continue
            controls = {'主板随机': market.get(day)}
            if source in ('A1', 'A2'):
                rule = sources.get('规则名单', {}).get(day)
                for name, ref, field in [('同批候选', record, 'candidates'),
                                         ('规则名单', rule, 'no_ladder' if source == 'A2' else 'codes')]:
                    controls[name] = None
                    if ref and ref['seal']['eligible']:
                        group = [dict(code=c, **lookup.get((day, c), missing)) for c in ref[field]]
                        path = ref['seal']['path'] if name == '规则名单' else f"{Path(seal['path']).parts[0]}/inputs/{day}/picks.csv"
                        controls[name] = dict(_batch(group), seats=group, path=path)
            left = _batch(seats)
            for name, right in controls.items():
                data['pairs'].append(_pair(source, day, seal['target_day'], name, left, right))
    _attribute(data, lookup, market)


def _attribute(data, lookup, market):
    groups = defaultdict(list)
    detail, weights, missed = [], [], []
    for t in data['trades']:
        if t['source'] == 'D1' or not t['eligible']:
            continue
        source, day, code = t['source'], t['signal_day'], t['code']
        ref = lookup.get((day, code), {})
        row = dict(source=source, signal_day=day, leg_id=t['leg_id'], code=code, standard=ref.get('net'))
        if t['status'] == '买不进':
            missed.append(dict(row, reason=ref.get('reason', '缺数')))
        if t['net'] is None:
            continue
        groups[source, day].append(t)
        base = market.get(day, {})
        random, standard = base.get('mean'), ref.get('net')
        end = max(t['sell_day'], ref.get('exit_day') or '', base.get('exit_day') or '')
        row.update(random=random, net=t['net'], selection=None, entry=None, exit=None, reason='',
                   partial=base.get('partial', True), target_day=t['target_day'], end=end)
        if standard is None:
            row['reason'] = '标准结果：'+ref.get('reason', '缺数')
        else:
            opening, buy = ref['opening'], t['buy_price']
            x = opening * (1 + standard + COST)
            row.update(opening=opening, x=x, entry=x/buy-x/opening, exit=(t['sell_price']-x)/buy)
            if random is None:
                row['reason'] = '主板随机：'+base.get('status', '缺数')
            else:
                row['selection'] = standard - random
                error = random + row['selection'] + row['entry'] + row['exit'] - t['net']
                if not math.isfinite(error) or abs(error) > 1e-9:
                    raise ValueError(f"{source} {t['leg_id']} 归因核对不平")
        detail.append(row)
    for (source, day), rows in groups.items():
        weighted = sum(t['amount']*t['net'] for t in rows) / sum(t['amount'] for t in rows)
        equal = fmean(t['net'] for t in rows)
        weights.append(dict(source=source, signal_day=day, weighted=weighted, equal=equal, position=weighted-equal))
    data['attribution'] = dict(detail=detail, weights=weights, missed=missed, D1='不适用')


def _verdict(rows):
    complete = [r for r in rows if r['complete']]
    values = [r['diff'] for r in complete]
    n = len(values)
    interval, warning = None, ''
    if n < 20:
        conclusion = f'不能判断（已有 {n} / 20 批）'
    else:
        mean = fmean(values)
        half = paper._t_crit(n-1, .025) * stdev(values) / math.sqrt(n)
        interval = [mean-half, mean+half]
        conclusion = '好过' if interval[0] > 0 else '不如' if interval[1] < 0 else '看不出差别'
        if any(a['end'] >= b['target_day'] for a, b in zip(complete, complete[1:])):
            warning = '批次有重叠，区间偏窄'
    paired = [r for r in rows if r['diff'] is not None]
    return dict(n=n, mean=fmean(values) if n else None, interval=interval, conclusion=conclusion,
                warning=warning, batches=len(paired), raw=fmean(r['diff'] for r in paired) if paired else None)


def _answers(data):
    from . import scorecard_pairs
    comparisons = []
    for source in (*ACCOUNTS, *LISTS):
        for control in (('主板随机', '同批候选', '规则名单') if source in ('A1', 'A2') else ('主板随机',)):
            rows = [r for r in data['pairs'] if r['source'] == source and r['control'] == control]
            paired = [r for r in rows if r['diff'] is not None]
            comparisons.append(dict(source=source, control=control, **_verdict(rows),
                                    paired_study=scorecard_pairs.compare(rows, _verdict),
                                    left=fmean(r['left']['mean'] for r in paired) if paired else None,
                                    right=fmean(r['right']['mean'] for r in paired) if paired else None))
    for row in comparisons:
        row['legacy_conclusion'] = row['conclusion']
        row['conclusion'] = row['paired_study']['conclusion']
    data['comparisons'] = comparisons
    answers = []
    for question, control in [('选股是否好过同日随机', '主板随机'), ('同批候选加入 AI 是否好过只用规则', '规则名单')]:
        results = [r for r in comparisons if r['control'] == control]
        text = '；'.join(f"{r['source']} {r['conclusion']}" + (f"（{r['n']} 批）" if r['n'] >= 20 else '') +
                        (f"，{r['warning']}" if r['warning'] else '') for r in results)
        answers.append(dict(question=question, results=results, text=text+'。'))
    results = []
    for source in ('A1', 'A2'):
        groups = defaultdict(list)
        for row in data['attribution']['detail']:
            if row['source'] == source:
                groups[row['signal_day']].append(row)
        rows = []
        for weight in data['attribution']['weights']:
            if weight['source'] != source:
                continue
            group = groups[weight['signal_day']]
            if all(r['selection'] is not None for r in group):
                rows.append(dict(weight, complete=not any(r['partial'] for r in group), target_day=group[0]['target_day'],
                                 end=max(r['end'] for r in group), **{k:fmean(r[k] for r in group)
                                                                    for k in ('selection', 'entry', 'exit')}))
        components = {key: _verdict([dict(r, diff=r[key]) for r in rows])
                      for key in ('selection', 'entry', 'exit', 'position')}
        n = components['selection']['n']
        conclusion = f'不能判断（已有 {n} / 20 批）' if n < 20 else '、'.join(
            name+'与零比较：'+components[key]['conclusion'] for name, key in
            [('选股','selection'), ('买入','entry'), ('卖出','exit'), ('仓位','position')])+f'（{n} 批）'
        if components['selection']['warning']:
            conclusion += '，'+components['selection']['warning']
        results.append(dict(source=source, n=n, components=components, conclusion=conclusion))
    text = '；'.join(f"{r['source']} {r['conclusion']}" for r in results)+'；D1 不适用。'
    answers.append(dict(question='差距来自选股、买入、卖出还是仓位', results=results, text=text))
    return answers


def _others(issues):
    try:
        calendar = [r for r in _csv(paths.DATA/'frozen_track.csv') if r['side']=='calendar']
        count = len({r['date'] for r in calendar})
        status = '、'.join(f'{k} {v}' for k, v in Counter(r['status'] for r in calendar).items())
    except BAD_INPUT as exc:
        count, status = None, '登记账未取到'
        issues.append(f'冻结规则：{exc}')
    others = [dict(source='冻结规则', batches=count, status=status, reason='有自己的登记账，原件没有逐批封存时间')]
    for name in ('三日模型', '五日模型', 'R21', '盲评', '因子', '首页行业', 'P0', '回踩', '策略进化'):
        others.append(dict(source=name, batches=None, status='批数待核', reason='未提供逐批原件，未纳入主表'))
    others.append(dict(source='2026-12-24 独立扫描', batches=1, status='隔离', reason='引用资料已变，隔离'))
    return others


def _build(inputs):
    issues = [f'{name}：无法读取原件摘要' for name, digest in inputs.items() if digest is None]
    sources = {}
    try:
        handover = next((p for p in ('../handover.json', '../../handover.json') if p in inputs), None)
        if not handover:
            raise ValueError('没有 handover.json，停采日待核')
        paused = set(_json(paths.DATA/handover)['paused_sessions'])
    except BAD_INPUT as exc:
        paused = set()
        issues.append(f'停采登记：{exc}')
    try:
        frame = bars.load(paths.DATA/'bars.csv.gz')
        if frame.empty:
            raise ValueError('没有日线')
        f = patterns.features(frame)
        days = set(frame.date)
    except BAD_INPUT as exc:
        issues.append(f'日线：{exc}')
        f, days = None, set()
    data = dict(through=None, version='M1', cost=COST, stress_cost=COST+EXTRA, inputs=inputs, answers=[],
                accounts={}, nights=[], trades=[], picks=[], pairs=[], attribution={}, others=[], issues=issues)
    starts = {}
    for source in (*ACCOUNTS, *LISTS):
        try:
            if source in ('A1', 'A2'):
                result = _paper(source, inputs)
            elif source == 'D1':
                result = _decision()
            else:
                result = _lists(source, inputs)
            records, trades, account, start, created = result
            for day, record in records.items():
                if not isinstance(record['codes'], list) or not all(isinstance(c, str) for c in record['codes']):
                    raise ValueError(f'{day} 名单格式不符')
            starts[source] = start, created
            sources[source] = records
            data['trades'].extend(trades)
            data['accounts'][source] = account if account else dict(portfolio=None, reason='不是账户')
            days.update(records)
            if account:
                days.update(account['curve'])
        except BAD_INPUT as exc:
            issues.append(f'{source}：{exc}')
            data['accounts'][source] = dict(portfolio=None, reason='原件未取到')
    data['through'] = max(days, default=None)
    for source, records in sources.items():
        start, created = starts[source]
        for day in sorted(days | paused):
            if start <= day <= data['through']:
                data['nights'].append(_night(source, day, records.get(day), created, paused))
    _selection(data, f, sources)
    data['answers'] = _answers(data)
    data['others'] = _others(issues)
    return data


def _rounded(value):
    if isinstance(value, dict):
        return {k:_rounded(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_rounded(v) for v in value]
    return round(value, 6) if isinstance(value, float) else value


def _pct(value):
    return '—' if value is None else f'{value:+.2%}'


def _money(value):
    return '—' if value is None else f'{value:,.2f}'


def equity_text(account, through) -> tuple[bool, str]:
    """当期权益可否直接列入表格，以及对应金额或有日期的待核说明。"""
    if not account:
        return False, '—（账户待核）'
    if 'equity' not in account and account.get('reason'):
        return False, f"—（{account['reason']}，账户待核）"
    curve = account.get('curve')
    if not curve or not through:
        return False, '—（估值日期待核）'
    if account.get('equity') is not None and curve.get(through) == account['equity'] and max(curve) == through:
        return True, _money(account['equity'])
    # D1 停采日不入曲线，末日未估值则可能有日期但值为 null。
    last = max((day for day, value in curve.items() if day < through and value is not None), default=None)
    if last:
        return False, f'旧值 {_money(curve[last])}（截至 {last}，当期待核）'
    return False, '—（估值待核）'


def is_simple_card(d):
    """旧通知简表只有三个账户，无逐日曲线；金额也须能由 Markdown 印证。"""
    accounts = d['accounts']
    if 'version' in d or set(accounts) != set(ACCOUNTS):
        return False
    try:
        if date.fromisoformat(d['through']).isoformat() != d['through']:
            return False
    except (TypeError, ValueError):
        return False
    fields = {'equity', 'max_drawdown', 'cumulative', 'filled', 'held', 'blocked'}
    return all(isinstance(a, dict) and fields <= a.keys() and 'curve' not in a
               and type(a['equity']) in (int, float) and math.isfinite(a['equity']) for a in accounts.values())


def _markdown(d, *, legacy=False):
    from . import scorecard_pairs
    simple = is_simple_card(d)
    lines = [f"# 统一成绩单 · 截至 {d['through'] or '日期待核'}", '']
    for i, a in enumerate(d['answers'], 1):
        lines.append(f"{i}. {a['question']}？{a['text']}")
    lines += scorecard_pairs.summary(d['comparisons'], _pct)
    lines += ['', '## 模拟账户', '', '|账户|期末权益（元）|累计|最大回撤|成交|在持|买不进|',
              '|---|---:|---:|---:|---:|---:|---:|']
    for source in ACCOUNTS:
        a = d['accounts'].get(source) or {}
        if legacy or simple:
            current = 'equity' in a
            text = _money(a['equity']) if current else f"—（{a['reason']}）"
        else:
            current, text = equity_text(a, d['through'])
        if not current:
            lines.append(f"|{source}|{text}|—|—|—|—|—|")
            continue
        label = '（估值待核）' if a['max_drawdown'] is None else ''
        lines.append(f"|{source}{label}|{text}|{_pct(a['cumulative'])}|{_pct(a['max_drawdown'])}|"
                     f"{a['filled']}|{a['held']}|{a['blocked']}|")
    lines += ['', 'A1、A2 按买入委托计成交；D1 按买卖指令计成交。权益沿用原账，D1 停采日不新增净值。',
              '', '## 同日对照', '', '次日开盘买、按规则卖。批内股票等权，批间等权。仅主板随机在已有次日行情、'
              '未结算与缺数合计不超过 1% 时，按各股最后收盘价暂计未结算收益、剔除缺数，仍算完整批。'
              '其余未结算整批等候。原始均值含缺数批，结论与 95% 区间只用完整配对。']
    for source in (*ACCOUNTS, *LISTS):
        lines += ['', f'### {source}', '', '|对照|有数批|本组|对照组|差|完整批差|95% 区间|结论|',
                  '|---|---:|---:|---:|---:|---:|---|---|']
        for r in d['comparisons']:
            if r['source'] != source:
                continue
            interval = ' ～ '.join(map(_pct, r['interval'])) if r['interval'] else '—（不足 20 批）'
            conclusion = '，'.join(filter(None, (r.get('legacy_conclusion', r['conclusion']), r['warning'])))
            lines.append(f"|{r['control']}|{r['batches']}|{_pct(r['left'])}|{_pct(r['right'])}|{_pct(r['raw'])}|"
                         f"{_pct(r['mean'])}|{interval}|{conclusion}|")
        lines.append('')
        for p in d['pairs']:
            if p['source'] != source:
                continue
            text = _pct(p['diff']) if p['diff'] is not None else '—（'+p['status']+'）'
            if p['control'] == '主板随机' and p['right']:
                group = p['right']
                text += f"（随机暂计 {group['provisional']} 只，缺数 {group['counts'].get('缺数', 0)} 只）"
            lines.append(f"- {p['signal_day']} 对{p['control']}：{text}" + ('，有缺数' if p['partial'] else ''))
    lines += ['', '— 表示没有可配对的结果或没有完整批次。A2 的规则对照先排除连板再取前五。',
              '', '## 差距来源', '', '|账户、委托|随机|选股|买入|卖出|统一净收益|说明|',
              '|---|---:|---:|---:|---:|---:|---|']
    attr = d['attribution']
    for r in attr['detail']:
        lines.append(f"|{r['source']} {r['leg_id']}|{_pct(r['random'])}|{_pct(r['selection'])}|{_pct(r['entry'])}|"
                     f"{_pct(r['exit'])}|{_pct(r['net'])}|{r['reason']}{'（对照缺数）' if r['partial'] else ''}|")
    lines += ['', '仓位差（按买入金额加权减等权，单列）：', '']
    for r in attr['weights']:
        lines.append(f"- {r['source']} {r['signal_day']}：{_pct(r['position'])}")
    for r in attr['missed']:
        lines.append(f"- {r['source']} {r['code']} {r['signal_day']} 没买到，标准结果 {_pct(r['standard'])}（{r['reason']}）")
    lines += ['', 'D1 差距来源：'+attr['D1']+'。', '', '## 缺了什么', '']
    for r in d['nights']:
        if r['status'] not in ('有单', '主动空仓'):
            lines.append(f"- {r['source']} {r['signal_day']}：{r['status']}（{r['reason']}）")
    for r in d['pairs']:
        if r['right'] and r['right']['counts'].get('缺数'):
            group = r['right']
            missing = group.get('missing') or [s['code'] for s in group['seats'] if s['status']=='缺数']
            lines.append(f"- {r['source']} {r['signal_day']}：{r['control']}缺数 {group['counts']['缺数']} 只（{'、'.join(missing)}）。")
    for r in d['trades'] + d['picks']:
        if r['eligible'] and r['status'] == '缺数':
            lines.append(f"- {r['source']} {r['signal_day']} {r['code']}：{r['reason']}。")
    lines.extend('- '+s for s in d['issues'])
    lines += ['', '### 其他来源', '']
    for r in d['others']:
        count = '—' if r['batches'] is None else str(r['batches'])
        lines.append(f"- {r['source']}：{count} 批，{r['status']}；{r['reason']}。")
    lines += ['', '## 逐笔明细', '', f"统一成本 {d['cost']:.1%}，压力成本 {d['stress_cost']:.1%}。"
              '未成交和在持不算净收益；D1 按买卖分行，收益列在卖单。', '',
              '|账户、委托|代码|动作|股数|买价 / 费|卖价 / 费|标记价|盈亏|原账|统一|压力|状态与原因|',
              '|---|---|---|---:|---|---|---:|---:|---:|---:|---:|---|']
    for t in d['trades']:
        label = '；'.join(x for x in (t['status'], t['reason'], t['return_reason'],
                                    '' if t['eligible'] else '只供回看') if x)
        lines.append(f"|{t['source']} {t['leg_id']}|{t['code']}|{t['action']}|{t['shares']}|"
                     f"{_money(t['buy_price'])} / {_money(t['buy_fee'])}|{_money(t['sell_price'])} / {_money(t['sell_fee'])}|"
                     f"{_money(t['mark'])}|{_money(t['pnl'])}|{_pct(t['original'])}|{_pct(t['net'])}|{_pct(t['stress'])}|{label}|")
    lines += ['', '### 事前席位', '']
    for n in d['nights']:
        if n.get('eligible'):
            lines.append(f"- {n['source']} {n['signal_day']}：{n['status']}，{n['evidence']}，"
                         f"{n['sealed']}；{n['proof']} `{n['path']}`")
    lines += ['', '|来源|版本|信号日|目标日|代码|统一|压力|状态与原因|', '|---|---|---|---|---|---:|---:|---|']
    for p in d['picks']:
        if p['eligible']:
            lines.append(f"|{p['source']}|{p['version']}|{p['signal_day']}|{p['target_day'] or '待核'}|{p['code']}|"
                         f"{_pct(p['net'])}|{_pct(p['stress'])}|{p['status']}，{p['reason']}|")
    lines += ['', '### 只供回看', '', '逐股明细见 `scorecard.json`。', '']
    for n in d['nights']:
        if n.get('eligible') is False:
            lines.append(f"- {n['source']} {n['signal_day']}：{n['count']} 只，{n['proof']}")
    return '\n'.join(lines)+'\n'


def run(out: Path | None = None) -> int:
    try:
        dest = (out or paths.DATA/'scorecard').resolve()
        root = paths.DATA.resolve()
        parts = dest.relative_to(root).parts if dest.is_relative_to(root) else ()
        folder = parts[0].lower() if parts else ''
        if folder.startswith('paper') or folder in ('decision', 'recs', 'daily', 'ai-runs', 'backup-receipts'):
            raise ValueError('输出目录不能在来源目录里')
        inputs = _inputs()
        data = _rounded(_build(inputs))
        raw = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)+'\n').encode()
        md = _markdown(json.loads(raw)).encode()
        if inputs != _inputs():
            raise ValueError('运行中原件有变化')
        dest.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest) as tmp:
            js, report = Path(tmp)/'scorecard.json', Path(tmp)/'成绩单.md'
            js.write_bytes(raw)
            report.write_bytes(md)
            saved = _json(js)
            if saved != data or report.read_bytes() != _markdown(saved).encode():
                raise ValueError('JSON 与 Markdown 不一致')
            for file in (js, report):
                file.replace(dest/file.name)
        print(f'成绩单：{dest}，问题 {len(data["issues"])} 项')
        return 2 if data['issues'] else 0
    except BAD_INPUT as exc:
        print(f'成绩单：{exc}', file=sys.stderr)
        return 1
