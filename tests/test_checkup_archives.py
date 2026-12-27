import pandas as pd

from ashare import checkup, paths, patterns, rules
from helpers import make_bars


def test_gap_days_count_only_settled_buys_and_no_pair_is_not_zero():
    trades = pd.DataFrame([('01', 'first', 1, 0.), ('02', 'first', 0, None),
                           ('03', 'first', 1, None), ('03', 'all', 1, .02)],
                          columns=['date', 'list', 'buy', 'rule'])
    trades = trades.assign(year='2026', gap_label=checkup.track.GAP_ORDER[1], exit='收盘', day1=0., d2=0., d3=0.)
    text = checkup.render(trades, pd.Timestamp('2026-12-17'))
    assert '| 首板次日 | 0 | — | — | — |' in text
    assert '+0.00% / 0%（1笔，1天）' in text


def test_archive_positions_survive_missing_rows_blocked_entries_and_empty_list(tmp_path, monkeypatch):
    days = ['2026-11-30','2026-12-01','2026-12-02','2026-12-03','2026-12-04']
    monkeypatch.setattr(paths, 'DAILY', tmp_path)
    directory = tmp_path/days[1]
    directory.mkdir()
    a, b, c = 'sh600001', 'sh600002', 'sh600003'
    pd.DataFrame([('first','sh609999',1), ('first',b,1), ('first',a,1), ('first',c,1),
                  ('ladder',b,3), ('ladder',a,3), ('ladder',c,2)],
                 columns=['list','code','boards']).to_csv(directory/'picks.csv', index=False)
    frames = [make_bars(code, [10.]*5, days=days, opens=[10.,10.,opening,10.,10.])
              for code, opening in [(a,10.), (b,11.), (c,10.)]]
    f = rules.prepare(patterns.signals(patterns.features(pd.concat(frames, ignore_index=True))))
    # 只有重建的突破，但 12-01 实发突破为空；11-30 没归档，应使用重建排序。
    ledger = f[(f.code == a) & f.date.isin(days[:2])][['code','date']].copy()
    ledger = ledger.assign(row=ledger.index, list='breakout', rule=.1, gap_label='平开')
    result = pd.DataFrame({'stable': pd.Series(dtype=bool), 'setup': pd.Series(dtype=str)})
    text = checkup.top_counts(f, ledger, result)
    def counts(setup):
        return [tuple(map(int, line.split('|')[2:5])) for line in text.splitlines()
                if line.startswith(f'| {rules.TITLES[setup]}·')]
    assert counts('breakout') == [(1,1,1), (3,1,1)]
    assert counts('first') == [(1,0,0), (3,1,1)]
    assert counts('top') == [(1,0,0), (3,1,1)]
    assert counts('ladder') == [(1,0,0), (3,1,2)]
