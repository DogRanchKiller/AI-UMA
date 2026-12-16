import json

import pandas as pd

from ashare import lens_identity as identity


def test_same_day_name_and_equal_day_pairing(tmp_path):
    panel = pd.DataFrame([
        ['2026-12-01', 'a', True, 1., 2.], ['2026-12-01', 'b', False, 10., -4.],
        ['2026-12-02', 'c', False, 10., 50.], ['2026-12-02', 'd', False, 2., 10.],
    ], columns=['date', 'code', 'identity_known', 'r1', 'y5'])
    for day, codes in [('2026-12-01', ['b']), ('2026-12-02', ['c', 'd']), ('2026-12-03', ['a'])]:
        pd.DataFrame([[c, '公司', 10.] for c in codes], columns=['code', 'name', 'pct']).to_csv(tmp_path / f'{day}.csv', index=False)
    names = identity._pool_names(tmp_path, '2026-12-02')
    table, matched, _ = identity._compare(panel, names)
    assert matched.tolist() == [False, True, True, False]
    assert table['rows'] == [['原有逐日身份', 1, 3, 1, 1, '+2.000%'], ['补核同日涨停池简称后', 3, 1, 1, 2, '-1.000%']]


def test_industry_starts_after_publication_and_expires(tmp_path):
    (tmp_path / 'csrc').mkdir()
    (tmp_path / 'csrc' / '2024-01-02.csv').write_text('code,industry\na,01\n', encoding='utf-8')
    days = ['2024-01-02', '2024-01-03', '2026-01-03']
    panel = pd.DataFrame(dict(date=days, code=['a'] * 3))
    counts = dict(identity._industry(tmp_path, panel, days)['rows'])
    assert counts['至少一个来源'] == 1
    assert counts['两源均缺'] == 2


def test_absent_codes_distinct_from_exit_and_future(tmp_path, monkeypatch):
    (tmp_path / 'index.json').write_text(json.dumps([dict(day=d, sha256='x') for d in ('2020-03-01', '2021-03-01')]), encoding='utf-8')
    (tmp_path / '2020-03-01.csv').write_text('code,industry\nsz000001,01\nsz000002,02\nsz000003,03\n', encoding='utf-8')
    monkeypatch.setattr(identity, '_quarter_names', lambda *args: {'sz000001': '甲', 'sz000002': '乙退', 'sz000003': '*ST丙'})
    table = identity._membership(tmp_path, '2020-04-01', pd.DataFrame(dict(code=['sz000001'])))
    assert table['rows'] == [['2020-03-01', 3, 2, 1, 1]]
    assert '乙退' in table['note']
