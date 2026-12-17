import json
from types import SimpleNamespace

import pandas as pd

from ashare import brief_changes as changes, daily, paths


def test_contiguous_sector_history_stops_at_gap_and_classification_change(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    day = '2026-12-17'
    days = list(next_days for _, next_days in zip(range(20), changes._prior_days(day)))
    row = dict(rank=1, share=6, members='same', n=10, up=4)
    current = dict(source='备用分类', rows={'机械':row})
    for rank, prior in enumerate(days, 2):
        old = dict(source='备用分类', rows={'机械':dict(row, rank=rank, share=5)})
        changes.save_industry(prior, old, daily._write_text)
    data = changes.trajectory(day, current)
    assert data['narrow'] == data['rising'] == ['机械']
    assert data['rows']['机械']['history'] == list(range(1, 21))
    (tmp_path/'brief'/'industry'/f'{days[4]}.json').unlink()
    assert changes.trajectory(day, current)['rows']['机械']['history'] == [1,2,3,4,5]
    for other in (dict(current, source='行情原档'), dict(current, rows={'机械':dict(row, members='new')})):
        data = changes.trajectory(day, other)
        assert data['rows']['机械']['history'] == [1] and data['rows']['机械']['changed']
        assert not data['comparable'] and not data['rising']


def test_largest_stock_excluded_and_only_traded_peers_count():
    frame = pd.DataFrame(dict(amount=[70,20,10,0], pct=[10,-1,-3,1], volume=[100,20,5,0]),
                         index=['sh600001','sh600002','sh600003','sh600004'])
    result = changes.sectors(frame, dict.fromkeys(frame.index, '机械'), True)
    row = result['rows']['机械']
    assert result['source'] == '备用分类'
    assert (row['weight'], row['n'], row['up'], row['mid'], row['rest']) == (70,3,1,-1,-2)


def test_unavailable_earlier_batch_no_exits(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    groups = dict(short=[], pull=[], trend=[], value=[])
    batch = dict(day='2026-12-07', groups=groups, poolMissing=False, risks={})
    prev = dict(day='2026-12-04', groups=dict(groups, short=['sz000001']))
    def build(complete=True):
        return changes.build(batch, {'sh600001':{}}, [], {}, complete)
    assert not build()['previous']
    for doc in [dict(prev, day='2026-12-03'), dict(prev, incomplete=True), dict(prev, groups={'short':[]}), prev]:
        daily._write_text(json.dumps(doc), tmp_path/'brief'/'2026-12-04.json')
        assert build()['before'] == ({'sz000001':['short']} if doc is prev else {})
    assert not build(False)['before']
    batch['poolMissing'] = True
    assert not build()['before']


def test_flow_counts_stock_occurrences_and_rejects_cross_source():
    close = SimpleNamespace(ok=True, source='新浪')
    audit = SimpleNamespace(close=close, noon=close, reason='异源')
    row = dict(code='sz000001', net_am=2, net_pm=-1.00000001)
    stocks = {'sz000001':dict(am=2, pm=-1)}
    picks = [row, row, dict(row,code='sh600002')]
    data = changes._flow(audit, picks, stocks)
    assert (data['out'], data['covered'], data['missing']) == (2,2,1)
    assert len(data['labels']) == 1
    audit.noon = SimpleNamespace(ok=True, source='东财')
    data = changes._flow(audit, picks, stocks)
    assert data['missing'] == 3 and data['covered'] == 0 and data['labels'] == {}
