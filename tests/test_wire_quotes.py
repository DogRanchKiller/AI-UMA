from datetime import timedelta

import pytest

from ashare import daily, sources
from test_daily import TODAY, _snap, env
from test_sources import qq


def test_fresh_qq_after_full_stale_em(env, monkeypatch):
    prior = _snap(TODAY - timedelta(days=3))
    monkeypatch.setattr(sources, 'snapshot', lambda: prior)
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: _snap(TODAY))
    frame, src = daily.take_snapshot(TODAY)
    assert daily._data_day(frame) == TODAY


def line(code):
    v = ['1'] * 51
    v[1:3] = ['甲', code[2:]]
    v[30] = '20261204150000'
    return f'v_{code}="{"~".join(v)}";'


def test_qq_drops_foreign_rows_and_retries_truncated(qq):
    replies, batches, waits = qq
    codes = ['sh600001', 'sz000001']
    full = ''.join(map(line, codes))
    replies.extend([(200, full + line('sh600002') + line('sh600001'))])
    assert sources.snapshot_qq(codes).code.tolist() == codes and len(batches) == 1
    replies.extend([(200, line(codes[0]) + 'v_sz000001="1~甲~000001";'), (200, full)])
    assert sources.snapshot_qq(codes).code.tolist() == codes and len(batches) == 3


def test_qq_missing_code_is_not_an_error(qq):
    replies, batches, waits = qq
    replies.extend([(200, line('sh600001') + 'v_pv_none_match="1";')])
    assert sources.snapshot_qq(['sh600001', 'sh600002']).code.tolist() == ['sh600001'] and len(batches) == 1


def test_qq_date_without_timestamp_is_not_a_quote(qq):
    replies, batches, _ = qq
    reply = line('sh600001').replace('20261204150000', '20261204broken') + line('sh600002')
    replies.append((200, reply))
    assert sources.snapshot_qq(['sh600001', 'sh600002']).code.tolist() == ['sh600002'] and len(batches) == 1
