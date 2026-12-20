import gzip
import json

import pytest

from ashare import link_pools, paths


DAY, PREV = '2026-10-08', '2026-09-30'


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)

    def write(name, text, day=DAY):
        path = tmp_path / ('themes' if name.startswith('20') else f'daily/{day}') / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding='utf-8-sig')
        return path

    return write


def market(day, rows):
    return 'trade_date,code,name,preclose,high,low,close,volume\n' + ''.join(
        f'{day},{row}\n' for row in rows)


def test_independent_comparison_and_heat(archive):
    path = archive('zt.csv', 'code,name,boards,industry\nsh600001,甲,2,钢铁\nsh600002,乙,,钢铁\n')
    before = path.read_bytes()
    archive('zt.csv', 'code,name,boards,industry\nsh600001,甲,1,钢铁\n', PREV)
    archive(f'{DAY}.csv', 'code,name,reason,high_days\nsh600001,甲,公告,4天3板\nsh600003,丙,,首板\n')
    archive(f'{PREV}.csv', 'code,name,reason\nsh600001,甲,公告\n')
    archive(f'{DAY}_blocks.csv', 'block,main_codes\n材料,sh600001 sh600003 sz300123\n')
    archive(f'{PREV}_blocks.csv', 'block,main_codes\n材料,sh600001\n旧题材,sh600001\n')
    archive('zb.csv', 'code,name,industry\nsh600004,丁,钢铁\n')
    archive('dt.csv', 'code,name,industry\nsh600004,丁,钢铁\n')
    archive('market.csv', market(DAY, ['sh600001,甲,8.05,8.859999999999998,8.1,8.859999999999998,100',
                                      'sh600002,乙,10,10,10,10,50', 'sh600003,丙,10,11,10,11,5',
                                      'sh600004,丁,10,11,9,9,40', 'sh600005,戊,10,11,10,10,30']))
    result = link_pools.run(DAY)
    assert path.read_bytes() == before
    zt = result['pools']['zt']
    assert zt['pool_only'] == zt['ths']['only_pool'] == ['sh600002']
    assert zt['price_only'] == zt['ths']['only_ths'] == ['sh600003']
    assert result['pools']['zb']['price_only'] == ['sh600005']
    assert result['pools']['dt']['price_codes'] == ['sh600004']
    assert result['ladder']['levels'] == {'2': ['sh600001'], 'unknown': ['sh600002']}
    assert result['heat']['industry'][0]['zt']['change'] == 1
    assert result['heat']['industry'][0]['dt']['change'] is None
    heat = {r['name']: r['zt'] for r in result['heat']['theme']}
    assert heat['材料']['change'] == 1 and heat['旧题材']['today'] is None
    json.dumps(result, allow_nan=False)


def test_yesterday_recovery_and_exact_progression(archive):
    archive('zt.csv', 'code,name,boards\nsh600001,甲,2\nsh600003,丙,4\n')
    archive('yzt.csv', 'code,name,y_boards,close\nsh600001,甲,1,10\nsh600002,乙,1,9\n'
            'sh600003,丙,2,11\nsh600004,丁,2,11\nsh600005,戊,3,11\n')
    archive('market.csv', market(PREV, [f'sh60000{i},名称,10,11,10,11,100' for i in range(1, 5)] +
                                         ['sh600005,戊,10,11,11,11,0']), PREV)
    archive('market.csv', market(DAY, ['sh600001,甲,10,11,11,11,100', 'sh600002,乙,10,11,9,9,100',
                                      'sh600003,丙,10,11,10,11,100', 'sh600004,丁,10,10,10,10,0']))
    result = link_pools.run(DAY)
    assert result['yesterday']['day'] == PREV
    assert result['yesterday']['unverified'] == ['sh600005']
    assert [x['status'] for x in result['ladder']['changes']] == ['promoted', 'broken', 'unknown', 'no_trade']
    first, second = result['ladder']['progression']
    assert (first['promoted'], first['total'], first['rate']) == (1, 2, .5)
    assert second['rate'] is None
    archive('zt.csv', 'code,name,boards\nsh600001,甲,1\n', PREV)
    incomplete = link_pools.run(DAY)
    assert incomplete['yesterday']['partial_recovery']
    assert incomplete['ladder']['progression'][0]['rate'] is None


def test_missing_rebuild_and_unconfirmed_zero(archive):
    archive('zt.csv', 'code,name,boards,pct,amount\nsh600001,甲,2,10,1000\n')
    archive('dt.csv', 'code,name\n')
    archive('dt.empty', '已核实')
    archive('zb.csv', 'code,name\n')
    archive('market.csv', market(PREV, ['sh600001,甲,10,11,10,11,10']))
    archive('midday.csv', market(DAY, ['sh600001,甲,10,11,10,11,10']))
    archive('yzt.csv', 'code,name,y_boards\nsh600001,甲,2\n', '2026-10-09')
    result = link_pools.run(DAY)
    assert result['coverage']['today']['zt.csv']['status'] == 'next_session_rebuild'
    assert result['pools']['zt']['count'] is result['pools']['zt']['price_count'] is None
    assert result['pools']['dt']['count'] == 0 and result['pools']['zb']['count'] is None
    assert result['ladder']['levels'] is None
    assert link_pools.run('2026-10-01')['status'] == 'closed'
    assert link_pools.run('2026-10-10')['status'] == 'closed'
    with pytest.raises(ValueError):
        link_pools.run('20261008')


def test_conflicting_board_heights_keep_both_sources(archive):
    archive('zt.csv', 'code,name,boards\nsh600001,甲,2\n')
    archive('zt.csv', 'code,name,boards\nsh600001,甲,1\n', PREV)
    archive('yzt.csv', 'code,name,y_boards\nsh600001,甲,3\n')
    for day in [PREV, DAY]:
        archive('market.csv', market(day, ['sh600001,甲,10,11,10,11,100']), day)
    archive(f'{PREV}.csv', 'code,name,reason\nsh600001,甲,材料\n')
    archive(f'{PREV}_blocks.csv', 'block,main_codes\n材料,sh600001\n')
    result = link_pools.run(DAY)
    assert result['yesterday']['board_conflicts'] == ['sh600001']
    assert result['ladder']['changes'][0]['status'] == 'unknown'
    assert result['ladder']['progression'][0]['promoted'] is None
    assert result['heat']['theme'][0]['yesterday_feedback']['unknown'] == 1


def test_unsupported_prices_and_sources(archive, tmp_path):
    archive('zt.csv', 'code,name,boards\nsh600001,甲,1\nsh600002,乙,1\nsh600003,ST核,1\nsz300100,丙,1\n')
    archive('zt.ths', '同花顺')
    archive(f'{DAY}.csv', 'code,name,reason\nsh600001,甲,材料\n')
    archive('dt.csv', 'code,name\nsh600001,甲\nsh600001,甲\n')
    archive('market.csv', market(DAY, ['sh600002,乙,10,13,10,11,10', 'sh600003,ST核,10,11,10,11,10',
                                      'sh600004,N样本,10,11,11,11,40', 'sh600005,未知,10,11,10,11,NaN']))
    with gzip.open(tmp_path/'bars.csv.gz', 'wt') as stream:
        stream.write('date,code,preclose,high,low,close,volume\n')
        for day in range(1, 31):
            stream.write(f'2026-09-{day:02},sz000001,10,10,10,10,1\n')
        stream.write(f'{DAY},sh600001,10,11,10,11,50\n')
    result = link_pools.run(DAY)
    assert result['pools']['zt']['count'] == 2
    assert result['pools']['zt']['ths']['independent'] is False
    assert result['pools']['zt']['unverified'] == ['sh600001', 'sh600002']
    assert result['coverage']['excluded']['short_history'] == ['sh600001']
    assert result['coverage']['excluded']['unknown'] == ['sh600005']
    assert result['pools']['dt']['count'] is None
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize('suffix', ['csv', 'json'])
def test_import_is_only_evidence(archive, tmp_path, suffix):
    archive(f'{DAY}.csv', 'code,name,reason\nsh600001,甲,公告\n')
    file = tmp_path/f'events.{suffix}'
    row = dict(day=DAY, code='600001', source='开盘啦', access='public_sample',
               published_at='2026-10-08T07:00:00Z', reason='题材')
    events = [row, row, dict(row, access='private'), dict(row, published_at='2026-10-08T16:00:00Z'),
              dict(row, access='authorized_export', reason='业绩'), dict(row, day=PREV)]
    text = json.dumps(events) if suffix == 'json' else ','.join(row) + '\n' + '\n'.join(
        ','.join(r.values()) for r in events)
    file.write_text(text, encoding='utf-8')
    result = link_pools.run(DAY, file=file)
    assert [r['reason'] for r in result['reasons']['sh600001']] == ['公告', '题材', '业绩']
    assert result['events']['rejected'] == {'duplicate': 1, 'access': 1, 'outside_day': 2}
    assert result['events']['kaipanla_codes'] == 1
    assert result['events']['full_market'] is result['pools']['zt']['count'] is None
