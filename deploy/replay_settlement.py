"""12 月 18 日离线续算。ASHARE_HOME 须为 hk1219/settlement 下尚不存在的 run-* 目录。

从项目根目录执行 python -m deploy.replay_settlement --source-data <17 日结算基线的 data>。
最后写出的 replay-receipt.json 表示三账均已核平，新的运行须使用新的隔离目录。
"""
import argparse
import gzip
import json
import os
import re
import shutil
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from ashare import bars, decision_sim as d1, paper, paths, recovered_recap


DAY = '2026-12-18'
PREVIOUS = '2026-12-17'
SUPPLEMENT = Path('supplement-close') / f'{DAY}-sources'


def prepare(source):
    home = paths.HOME
    if (not os.environ.get('ASHARE_HOME') or home == paths.ROOT
            or home.parent.parts[-2:] != ('hk1219', 'settlement') or not home.name.startswith('run-')
            or source == paths.DATA or source.is_relative_to(home)):
        raise ValueError('ASHARE_HOME 必须是独立的 hk1219/settlement/run-* 新目录')
    home.mkdir(parents=True, exist_ok=False)

    def copy(rel):
        dst = paths.DATA / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / rel, dst)

    for name in ('provenance.json', 'market.candidate.csv', 'tencent-20261218-postclose.json.gz',
                 'indices.json', 'checks.json', 'flow/ths_zt.csv', 'flow/em_zb.csv', 'flow/ths_dt.csv',
                 'flow/sina_flow.csv', 'flow/raw/ths_project_receipt.json', 'flow/raw/ths_project_zt.json'):
        copy(SUPPLEMENT / name)
    copy('bars.csv.gz')
    for folder in ('paper', 'paper-a2'):
        root = source / folder
        for name in ('account.json', 'hs300.csv', 'ledger.json', 'settled.csv'):
            copy(Path(folder) / name)
        for pattern in ('corrections.csv', 'orders/????-??-??*.json', 'drafts/????-??-??.json',
                        'inputs/????-??-??/manifest.json', 'inputs/????-??-??/picks.csv',
                        'inputs/????-??-??/state.json', 'inputs/????-??-??/holdings.csv',
                        'inputs/????-??-??/复盘.md', 'inputs/????-??-??/themes.csv',
                        'inputs/????-??-??/k_????????.md'):
            for file in root.glob(pattern):
                copy(file.relative_to(source))
    for name in (f'decision/D1/plans/{DAY}.json', f'decision/D1/book/{PREVIOUS}.json'):
        copy(name)
    for pattern in (f'daily/{DAY}/auction.csv', f'daily/{DAY}/midday.csv', f'daily/{DAY}/midday.sha256',
                    f'minute/{DAY}/slots/????.json', 'user_picks/receipts.jsonl'):
        for file in source.glob(pattern):
            copy(file.relative_to(source))


def market():
    frame, source, _ = recovered_recap.snapshot(DAY)
    raw = paths.DATA / SUPPLEMENT / 'tencent-20261218-postclose.json.gz'
    if paper._digest(raw) != source['sha256'][raw.name]:
        raise ValueError('腾讯原件摘要不符')
    batches = json.loads(gzip.decompress(raw.read_bytes()))['batches']
    quotes = {}
    for batch in batches:
        for code, text in re.findall(r'v_((?:sh|sz)\d{6})="([^"\r\n]+)"', batch['response']):
            if code in quotes:
                raise ValueError('腾讯原件代码重复')
            quotes[code] = text.split('~')
    for row in frame.itertuples():
        fields = quotes[row.code]
        if (not re.fullmatch(r'20261218\d{6}', fields[30]) or not
                source['quote_time_range'][0] <= fields[30] <= source['quote_time_range'][1]
                or tuple(float(fields[i]) for i in (3, 4, 5, 6, 33, 34)) !=
                (row.close, row.preclose, row.open, row.volume, row.high, row.low)):
            raise ValueError(f'{row.code} 日期或量价与腾讯收盘原件不符')
    history = bars.load()
    extra = bars.from_snapshot(frame, date.fromisoformat(DAY))
    if history.date.max() != PREVIOUS or len(extra) != len(frame):
        raise ValueError('日线基线或新增行数不符')
    prev = history.loc[history.date.eq(PREVIOUS)].set_index('code').close
    bars.save(bars.upsert(history, extra))
    return frame, prev, dict(kind='隔离事后续算', source=source['source'], day=DAY,
                             quote_time_range=source['quote_time_range'], retrieved_at_range=source['retrieved_at_range'],
                             rows=len(frame), raw_sha256=source['sha256'][raw.name],
                             market_sha256=source['sha256']['market.candidate.csv'])


def check_marks(marks, prev, today):
    for code, mark in marks.items():
        if prev.get(code) != mark or today.get(code) != mark:
            raise ValueError(f'{code} 持仓标价、17 日收盘与 18 日昨收不符')


def paper_result(account, prev, today, provenance):
    with paper._account_dir(account) as original:
        root = paths.PAPER
        old = paper._read(root / 'ledger.json')
        if old['last_settled'] != PREVIOUS or old['account']['id'] != account:
            raise ValueError(f'{account} 前账日期或账户不符')
        marks = {p['code']: p['last_close'] for p in old['agent']['positions']}
        check_marks(marks, prev, today)
        evidence = {}
        for record in paper._orders():
            signal = record['order']['signal_day']
            draft = root / 'drafts' / f'{signal}.json'
            order = root / 'orders' / f'{signal}.json'
            receipt = order.with_suffix('.receipt.json')
            received = datetime.fromisoformat(record['received_at']).astimezone(d1.BJ)
            if (signal > PREVIOUS or received.date().isoformat() != signal or received.hour >= 19
                    or paper._read(order) != record):
                raise ValueError(f'{account} {signal} 收单日期不符')
            paper._sealed(signal, record['inputs_sha256'])
            if draft.exists() and (paper._digest(draft) != record['order_sha256'] or paper._read(draft) != record['order']):
                raise ValueError(f'{account} {signal} 原始订单不符')
            evidence[signal] = dict(record_sha256=paper._digest(order), draft_checked=draft.exists(),
                                    manifest_sha256=record['inputs_sha256'],
                                    receipt=paper._read(receipt) if receipt.is_file() else None)
        # 冻结的 _calendar 在缺当日指数时会取网。离线时只让它使用已复制的缓存。
        with patch.object(paper.net, 'get_json', side_effect=ValueError('离线续算，仅使用指数缓存')):
            result = paper._settle(print, account, original)
        agent, before = result['agent'], old['agent']
        if (result['last_settled'] != DAY or result['blocked'] or result['orders'] != old['orders']
                or result['days'][:-1] != old['days'] or agent['equity'][:-1] != before['equity']
                or agent['cash'][:-1] != before['cash'] or result['corrections'] != old['corrections']
                or result['code_changed'] or PREVIOUS not in evidence and PREVIOUS not in result['missed']):
            raise ValueError(f'{account} 历史账、凭据、漏单或指纹不符')
        cash = paper._d(before['cash'][-1])
        for trade in agent['trades']:
            if trade['target_day'] == DAY and trade['buy_price'] is not None:
                cash -= paper._d(trade['buy_price']) * trade['shares'] + paper._d(trade['buy_fee'])
            if trade['sell_day'] == DAY:
                cash += paper._d(trade['sell_price']) * trade['shares'] - paper._d(trade['sell_fee'])
        equity = cash
        for pos in agent['positions']:
            amount = paper._money(paper._d(pos['shares']) * paper._d(pos['last_close']))
            equity += amount - paper._fee(amount, result['account']['fees'], True)
        if cash != paper._d(agent['cash'][-1]) or equity != paper._d(agent['equity'][-1]):
            raise ValueError(f'{account} 当日现金或清算权益不平')
        result['replay'] = provenance
        paper._write(root / 'ledger.json', result)
        return dict(prior_marks=marks, cash=float(cash), equity=float(equity), missed=result['missed'],
                    orders=evidence, hs300=result['hs300'][-1] if result['hs300'] else None,
                    ledger_sha256=paper._digest(root / 'ledger.json'))


def decision_result(frame, prev, today, provenance):
    path = d1._root() / 'plans' / f'{DAY}.json'
    baseline = d1._root() / 'book' / f'{PREVIOUS}.json'
    old, plan = d1._read(baseline), d1._read(path)
    d1._seal_target(plan, datetime.fromisoformat(plan['sealed']), DAY)
    if old['day'] != PREVIOUS or plan['day'] != PREVIOUS:
        raise ValueError('D1 结算基线与预案日期不符')
    marks = {code: pos['mark'] / 100 for code, pos in old['account']['positions'].items()}
    check_marks(marks, prev, today)
    before = old['account']['cash']
    book = d1._settle(DAY, plan, old, d1._market_bars(frame))
    cash = before
    for trade in book['trades']:
        if trade.get('price'):
            sign = 1 if trade['action'] in ('减仓', '清仓') else -1
            cash += sign * trade['qty'] * trade['price'] - trade['fee']
    equity = cash + sum(p['qty'] * p['mark'] for p in book['account']['positions'].values())
    if cash != book['account']['cash'] or equity != book['equity']:
        raise ValueError('D1 逐笔现金或权益不平')
    book['replay'] = provenance
    out = baseline.with_name(f'{DAY}.json')
    d1._save(out, book)
    return dict(prior_marks=marks, cash=cash/100, equity=equity/100, plan_sha256=paper._digest(path),
                sealed=plan['sealed'], baseline_sha256=paper._digest(baseline), book_sha256=paper._digest(out))


def run(source):
    prepare(source.resolve())
    frame, prev, provenance = market()
    today = frame.set_index('code').preclose
    result = {account: paper_result(account, prev, today, provenance) for account in ('A1', 'A2')}
    result['D1'] = decision_result(frame, prev, today, provenance)
    receipt = paths.HOME / 'replay-receipt.json'
    paper._write(receipt, dict(market=provenance, accounts=result, generated=paper._now().isoformat()))
    print(receipt)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-data', type=Path, required=True)
    run(parser.parse_args().source_data)
