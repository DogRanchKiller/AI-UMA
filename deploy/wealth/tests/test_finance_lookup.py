"""隔离树真实归档联验；反例只改读回的内存副本。"""
import json

import pytest

from ashare import finance_lookup as query


DAY = '2026-12-16'
sample = pytest.mark.skipif(not (query._DATA / 'reader-test/versions.json').is_file(),
                            reason='需 finance-1217 本机试验档')


@pytest.mark.parametrize('code,day', [('300001', DAY), ('sh000001', DAY), ('600000', '20261216'),
                                      ('../600000', DAY), ('600000', '2026-02-30')])
def test_bad_key(code, day):
    with pytest.raises(ValueError):
        query.lookup(code, day)


@sample
def test_strict_join():
    result = query.lookup('600000', DAY)
    json.dumps(result, allow_nan=False)
    assert result['code'] == 'sh600000' and result['price']['close'] == 10.4
    assert result['precision'] is None and result['price']['preclose'] == 10.32
    assert result['slot_1500'] is result['cash_dividend'] is None
    assert result['status'] is None and not result['financial']['visible']
    assert result['flow'] == dict(source='sina', status='ok', net_yuan=41683949.82)
    assert (result['split']['am_yuan'], result['split']['pm_yuan']) == (11506752.74, 30177197.08)
    assert result['split']['date_basis'] == 'midday.sha256'
    assert result['split']['pm_per_minute'] == pytest.approx(30177197.08 / 120)
    assert result['split']['pm_share'] == pytest.approx(30177197.08 / 255972843 * 100)
    assert result['split']['pm_price_pct'] == pytest.approx(100 * (100.78 / 100.19 - 1))
    other = result['comparison']
    assert other['direction'] == 'opposite' and other['tencent_rank_yuan'] == -5451900
    assert other['requested_at'].startswith('2026-12-17')


@sample
@pytest.mark.parametrize('day,reason', [('2026-12-07', '无日期摘要'), ('2026-12-11', '无日期摘要'),
                                        ('2026-12-15', '不同源')])
def test_cannot_borrow_v2_or_split(monkeypatch, day, reason):
    monkeypatch.setattr(query, '_comparison', lambda *a: pytest.fail('旧日不应读取 V2'))
    result = query.lookup('sh600000', day)
    assert result['split'] is None and result['comparison'] is None
    assert reason in ' '.join(result['gaps'])
    assert (result['status'] is None) == (day == '2026-12-15')


@sample
def test_absent_or_excessive_flow_is_not_zero():
    result = query.lookup('600221', DAY)
    assert result['flow']['net_yuan'] is None and result['flow']['status'] == 'missing'
    assert result['split'] is None and result['comparison'] is None
    result = query.lookup('sh600527', DAY)
    assert result['split'] is None and '超过午后成交额' in ' '.join(result['gaps'])


@sample
def test_st_suspension_and_unpriced_day():
    suspended = query.lookup('600078', '2022-02-25')
    assert suspended['status']['is_st'] is True and suspended['status']['trading'] is False
    assert suspended['precision'] is None and suspended['flow'] is None
    bars = query.lookup('600000', '2026-11-16')
    assert bars['price']['source'] == 'bars.csv.gz' and bars['price']['close'] == 10.78
    assert bars['flow'] is None and bars['price']['name_eligible'] is None
    assert bars['precision']['verified_by'] == 'csv'
    assert (bars['precision']['exact_shares'], bars['precision']['exact_fen']) == (96415701, 102791651195)
    missing = query.lookup('600255', '2026-12-14')
    assert missing['price'] is missing['status'] is missing['flow'] is None
    point = missing['slot_1500']
    assert (point['price_yuan'], point['volume_lots'], point['amount_yuan']) == (3.07, 2407216, 750488295)
    assert point['quote_at'] == '20261214150009' and point['collected_at'] == '2026-12-14T15:00:17+08:00'
    assert point['sha256'] == '2a06f85ae07f0c08c4676821a2c3dd68d7e7272b6173cab33738adafac1048bc'


@sample
@pytest.mark.parametrize('code,day,values,prices', [
    ('sh600763', '2026-11-25', (34.47, 34.02), (34.12, 34.44, 33.51, 33.60)),
    ('sh600380', '2026-12-01', (10.13, 9.58), (9.6, 9.88, 9.52, 9.8)),
])
def test_preclose_conflict_is_local(code, day, values, prices):
    result = query.lookup(code, day)
    price = result['price']
    assert price['preclose'] is None
    assert price['preclose_conflict'] == {'bars.csv.gz': values[0], 'daily_bs.parquet': values[1]}
    assert tuple(price[k] for k in ('open', 'high', 'low', 'close')) == prices
    assert list(result['precision']) == ['issues'] and 'study_preclose' in result['precision']['issues']
    cash = result['cash_dividend']
    assert cash['ex_date'] == day and cash['unit'] == 'CNY/share before tax'
    assert cash['cash'] == {'sh600763': 0.45, 'sh600380': 0.55}[code] and cash['available_at'] is None


@sample
def test_no_substitute_point_or_dividend(monkeypatch):
    from ashare import finance_intraday, finance_dividends

    def points(day, channel, *, code):
        return dict(day=day, channel=channel, code=code, provider='腾讯',
                    points=[dict(minute='14:59', issues=[]), dict(minute='15:00', issues=['过期报价'])])

    monkeypatch.setattr(finance_intraday, 'minute_quality', points)
    result = query.lookup('600255', '2026-12-14')
    assert result['slot_1500'] is result['price'] is result['flow'] is None
    rows = finance_dividends.events('sh600380', '2026-12-01', '2026-12-01')
    monkeypatch.setattr(finance_dividends, 'events', lambda **kwargs: rows)
    with pytest.raises(ValueError, match='除息证券日'):
        query._cash_dividend('sh600763', '2026-11-25', [])
    monkeypatch.setattr(finance_dividends, 'events', lambda **kwargs: rows.iloc[:0])
    result = query.lookup('600763', '2026-11-25')
    assert result['cash_dividend'] is result['price']['preclose'] is None


@sample
def test_lot_rounding_is_not_exact():
    result = query.lookup('600000', '2026-11-26')
    assert result['price']['preclose'] == 10.67
    assert result['precision'] == {'issues': ['study_whole_lot_only']}


@sample
def test_absent_precision_does_not_hide_conflict(monkeypatch):
    monkeypatch.setattr(query, '_PRECISION', '0' * 64)
    result = query.lookup('600763', '2026-11-25')
    assert result['precision'] is None and '精度旁证缺归档' in ' '.join(result['gaps'])
    assert result['price']['preclose'] is None and result['price']['preclose_conflict']['bars.csv.gz'] == 34.47


@sample
def test_checked_archives(monkeypatch):
    from ashare import finance_long

    monkeypatch.setitem(finance_long._SHA256, 'bars', '0' * 64)
    with pytest.raises(ValueError, match='归档摘要不符'):
        query.lookup('600000', '2026-11-16')


@sample
def test_precision_integrity_and_binding(monkeypatch):
    row = query._recent('sh600000', '2026-11-16')
    for changed in [dict(revision='0' * 64), dict(code='sh600763'), dict(date='2026-11-17'),
                    dict(amount=row['amount'] + 1), dict(volume_shares=row['volume_shares'] + 1)]:
        with pytest.raises(ValueError, match='报告原值不符'):
            query._precision({**row, **changed})
    monkeypatch.setattr(query.Path, 'read_bytes', lambda path: b'bad')
    with pytest.raises(ValueError, match='SHA-256'):
        query._precision(row)


@sample
@pytest.mark.parametrize('code,day,reported,study,checks', [
    ('600000', '2026-12-04', (78101900, 80484706300), (78101866, 80484706261), ('nearest', 'nearest')),
    ('600006', '2026-12-10', (8198500, 3743807600), (8198500, 3743807600), ('equal', 'equal')),
    ('600004', '2026-12-09', (12060600, 9797742700), (12060550, 9797742650), ('half_up_even', 'half_up')),
])
def test_snapshot_precision(code, day, reported, study, checks):
    p = query.lookup(code, day)['precision']
    assert p['snapshot']['source'] == 'market.csv' and p['study']['source'] == 'daily_bs.parquet'
    for name, expected in [('snapshot', reported), ('study', study)]:
        assert (p[name]['shares'], p[name]['fen']) == expected
    assert (p['volume_check'], p['amount_check']) == checks and p['explainable']


@sample
def test_half_yuan_down_and_invalid_inputs():
    row = query._recent('sz000007', '2026-12-09')
    study = query._long(row['code'], row['date'], [])
    p = query._snapshot_precision(row, study)
    assert p['amount_check'] == 'half_down_even' and p['snapshot']['fen'] == 6116336000
    assert p['study']['fen'] == 6116336050 and p['explainable']
    for changed in [dict(code='sh600000'), dict(date='2026-12-08')]:
        with pytest.raises(ValueError, match='证券日冲突'):
            query._snapshot_precision(row, {**study, **changed})
    for changed in [dict(tradestatus=0), dict(preclose=1), dict(amount=0.001), dict(volume_shares=2.5)]:
        assert 'issues' in query._snapshot_precision(row, {**study, **changed})
    # 相差一分，但结果不是整元，也不等于原值。
    changed = query._snapshot_precision({**row, 'amount': 61163360.49}, study)
    assert not changed['explainable'] and changed['amount_check'] == 'unexplained'


@pytest.mark.parametrize('reported,study,reason', [
    (101, 101, 'equal'), (100, 149, 'nearest'), (200, 151, 'nearest'),
    (100, 150, 'unexplained'), (200, 150, 'half_up_even'), (200, 250, 'half_down_even'),
    (300, 250, 'half_up'), (300, 249, 'unexplained'), (249, 250, 'unexplained'),
])
def test_rounding_boundary(reported, study, reason):
    assert query._rounding(reported, study) == reason


@sample
def test_observation_day_is_excluded():
    observation = query.lookup('600000', '2026-12-17')
    later = query.lookup('600000', '2026-12-18')
    assert not observation['financial']['visible'] and observation['financial']['report'] is None
    assert later['financial']['visible'] and later['financial']['report']['observed_on'] == '2026-12-17'
    assert later['price'] is later['flow'] is later['comparison'] is None


@sample
def test_missing_optional_sources(monkeypatch):
    def absent(*args):
        raise ModuleNotFoundError(name='ashare.finance_db')

    monkeypatch.setattr(query, '_comparison', absent)
    result = query.lookup('600000', DAY)
    assert result['comparison'] is None and 'finance_db' in ' '.join(result['gaps'])
    assert result['flow']['net_yuan'] == 41683949.82 and result['split']['pm_yuan'] == 30177197.08


@sample
@pytest.mark.parametrize('key,value', [('market_sha256', '0' * 64), ('source_sha256', '0' * 64),
                                       ('flow_source', 'eastmoney')])
def test_session_conflict(monkeypatch, key, value):
    from ashare import finance_reader

    read = finance_reader.read_range
    monkeypatch.setattr(finance_reader, 'read_range', lambda *a: read(*a).assign(**{key: value}))
    with pytest.raises(ValueError, match='跨时段收盘'):
        query.lookup('600000', DAY)


@sample
def test_db_wrong_source_day(monkeypatch):
    from ashare import finance_db

    read = finance_db.read_batch

    def stale(batch_id):
        result = read(batch_id)
        for r in result['data']['flows']:
            if r['code'] == 'sh600000' and r['source'] == 'sina':
                r['source_day'] = '2026-12-15'
        return result

    monkeypatch.setattr(finance_db, 'read_batch', stale)
    with pytest.raises(ValueError, match='V2 对照日期冲突'):
        query.lookup('600000', DAY)
