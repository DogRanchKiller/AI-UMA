"""仅限 finance-1217 隔离树的离线样例：python -B -m ashare.finance_replay 阶段。

依次运行 fail、fail、quotes、recover、status，每次开新进程。全部时间、超时和遮值
均为模拟，不证明历史可见性。收盘价、资金及 HTTP 状态取自本机公开市场存档。
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import sqlite3
import zlib
from contextlib import closing, contextmanager
from pathlib import Path

from .finance_health import Field, Sample, ready, reconcile, record, select_field


TREE = Path(__file__).resolve().parents[1]
HOME = TREE / 'data' / 'health-test'
DAY = '2026-12-16'
QUOTES = ('qq/quote', 'tdx/g4day')
TF = {'tf/day': 'tf600000.SH', 'tf/minute': 'tfmin', 'tf/quote': 'tfrt'}


@contextmanager
def ledger(directory: Path = HOME):
    """在同一事务内读取和提交两个账本，异常时一起回滚。子目录仅用于独立测试。"""
    directory = directory.resolve()
    db = directory / 'health.sqlite3'
    if (TREE.parts[-3:] != ('data', 'wt', 'finance-1217') or not directory.is_relative_to(HOME)
            or db.is_symlink() or (db.exists() and db.stat().st_nlink != 1)):
        raise ValueError('只允许隔离树 data/health-test 下的独立账本')
    directory.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db)) as conn, conn:
        # 每个库最多 1 MiB，留出测试副本及事务回滚日志的空间。
        pages = 1048576 // conn.execute('PRAGMA page_size').fetchone()[0]
        conn.execute(f'PRAGMA max_page_count={pages}')
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('CREATE TABLE IF NOT EXISTS ledger (id INTEGER PRIMARY KEY, snapshot BLOB NOT NULL)')
        row = conn.execute('SELECT snapshot FROM ledger WHERE id=1').fetchone()
        state = json.loads(zlib.decompress(row[0])) if row else {'health': {}, 'pending': {}}
        yield state
        blob = zlib.compress(json.dumps(state, separators=(',', ':'), allow_nan=False).encode())
        if not row or row[0] != blob:
            conn.execute('INSERT OR REPLACE INTO ledger VALUES (1, ?)', (blob,))


def _samples():
    data = TREE.parents[1]
    folder = data / 'daily' / DAY
    if (folder / 'source.txt').read_text(encoding='utf-8').strip() != '腾讯行情 + 新浪资金（口径和东财不同）':
        raise ValueError('样本来源不符')
    with (folder / 'market.csv').open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    if (len(rows) != 3189 or len({r['code'] for r in rows}) != len(rows)
            or any(r['trade_date'] != DAY for r in rows)):
        raise ValueError('样本日期、数量或唯一性不符')
    with gzip.open(data / 'review/p0-1217/pc-probe.json.gz') as f:
        probe = json.load(f)
    if probe['tdx20261216']['status'] != 200 or probe['flow']['status'] != 200:
        raise ValueError('通达信日包或腾讯资金不可用')
    return rows, probe


def _step(state, phase, rows, probe):
    previous = state.get('phase')
    if phase == previous:
        if phase != 'fail':
            return
    elif (previous, phase) not in {(None, 'fail'), ('recover', 'fail'), ('fail', 'quotes'), ('quotes', 'recover')}:
        raise ValueError('请按 fail → quotes → recover 顺序回放')

    # 每轮从独立的模拟秒数开始；同一故障重投只复核队列，不累计接口失败次数。
    if phase == 'fail' and previous != 'fail':
        state['round'] = state.get('round', 0) + 1
    now = (state['round'] - 1) * 1000 + {'fail': 0, 'quotes': 120, 'recover': 121}[phase]
    health = state['health']
    decisions = []
    if phase == 'fail' and previous != 'fail':
        state['http'] = {ep: probe[key]['status'] for ep, key in TF.items()}
        for ep, status in state['http'].items():
            health = record(health, ep, {200: 'ok', 403: 'denied'}[status], now=now)
        health = record(health, QUOTES[1], 'timeout', now=now)
        state['restored'] = 0
    if phase == 'quotes':
        if not ready(health, QUOTES[1], now=now):
            raise ValueError('日包接口还在冷却')
        health = record(health, QUOTES[1], 'ok', now=now)

    if phase != 'recover':
        for row in rows:
            key = Field(row['code'], DAY, 'daily', 'close', 'CNY', 'raw', 'daily-bar')
            if phase == 'fail':
                decisions.append(select_field(key, QUOTES, [], as_of=now))
                continue
            archived = Sample(key, QUOTES[0], now, float(row['close']))
            pack = Sample(key, QUOTES[1], now, probe['tdx20261216']['rows'][key.code][3])
            agreed = select_field(key, QUOTES, [archived, pack], as_of=now)
            filled = select_field(key, QUOTES, [pack], as_of=now)
            if agreed['source'] != archived.source or filled['source'] != pack.source or filled['value'] != archived.value:
                raise ValueError(f'{key.code} 收盘价不一致，整批回滚')
            decisions.append(filled)
        if phase == 'quotes':
            state['restored'] = len(decisions)

    flow = Field('sh600000', DAY, 'daily', 'net_main', 'CNY', 'raw', 'daily-main')
    qq = next(x for x in probe['flow']['rows'] if x['date'] == DAY)
    sina = next(r for r in rows if r['code'] == flow.code)
    other = Sample(flow, 'qq/flow', now, int(qq['mainNetIn']))
    original = Sample(flow, 'sina/flow', now, float(sina['net_main']))
    state['flow_cny'] = {other.source: other.value, original.source: original.value}
    candidates = [other, original] if phase == 'recover' else [other]
    decisions.append(select_field(flow, [original.source], candidates, as_of=now))
    pending = reconcile(state['pending'], decisions)
    if len(pending) != {'fail': 3190, 'quotes': 1, 'recover': 0}[phase]:
        raise ValueError('队列核对不通过，整批回滚')
    state.update(phase=phase, simulated_seconds=now, health=health, pending=pending)


def replay(phase: str, directory: Path = HOME) -> dict:
    """status 只读账本状态；已完成一轮后再次 fail 开始新一轮。"""
    with ledger(directory) as state:
        if phase != 'status':
            _step(state, phase, *_samples())
        pending = state['pending']
        now = state.get('simulated_seconds', 0)
        summary = {k: v for k, v in state.items() if k not in ('pending', 'health')}
        summary.update(simulation='clock, availability, timeout, masking; not historical visibility',
                       pending=len(pending), remaining=sorted({x['target']['field'] for x in pending.values()}),
                       ready={ep: ready(state['health'], ep, now=now) for ep in state['health']},
                       daily=state['health'].get(QUOTES[1]))
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=['fail', 'quotes', 'recover', 'status'])
    print(json.dumps(replay(parser.parse_args().phase), allow_nan=False))
