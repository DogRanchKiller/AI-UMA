from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest

from ashare import paths, themes

DAY = date(2026, 12, 4)
NINE25 = str(int(datetime(2026, 12, 4, 9, 25, tzinfo=timezone(timedelta(hours=8))).timestamp()))


def _stock(code, market, name, reason='算力+国资'):
    return {'code': code, 'market_id': market, 'name': name, 'reason_type': reason, 'high_days': '首板',
            'limit_up_type': '换手板', 'first_limit_up_time': NINE25, 'last_limit_up_time': NINE25,
            'open_num': 2, 'order_amount': 4135547.2, 'change_rate': 10.02}


STOCKS = [_stock('600120', 17, '浙江东方'), _stock('688489', 17, '三未信安'), _stock('000555', 33, '神州信息'),
          _stock('300001', 33, '特锐德'), _stock('600001', 17, '*ST 甲')]
BLOCKS = [{'code': '885728', 'name': '人工智能', 'change': -3.77, 'limit_up_num': 16, 'continuous_plate_num': 8,
           'high': '6天4板', 'days': 3,
           'stock_list': [{'code': '600120', 'market_id': 17}, {'code': '300001', 'market_id': 33}]}]


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'SITE', tmp_path / 'site')
    monkeypatch.setattr(paths, 'SITE_KEY', tmp_path / 'site_key.json')
    monkeypatch.setattr(themes.time, 'sleep', lambda s: None)
    calls = []

    def get_json(url, params):
        calls.append((url.rsplit('/', 1)[1], dict(params)))
        if url.endswith('block_top'):
            return {'status_code': 0, 'data': BLOCKS}
        page, limit = params['page'], params['limit']
        info = STOCKS[(page - 1) * limit:page * limit]
        return {'status_code': 0, 'data': {'date': params['date'], 'page': {'total': len(STOCKS)}, 'info': info}}
    monkeypatch.setattr(themes.net, 'get_json', get_json)
    monkeypatch.setattr(themes, 'PAGE', 2)
    return calls


def test_fetch_pages_and_keeps_main_board_only(api):
    stocks, blocks = themes.fetch(DAY)
    assert [c['page'] for n, c in api if n == 'limit_up_pool'] == [1, 2, 3]
    assert stocks['code'].tolist() == ['sh600120', 'sz000555']       # 科创、创业、ST 都不要
    row = stocks.iloc[0]
    assert (row['reason'], row['first_seal'], row['high_days'], row['seal_amount']) == ('算力+国资', '09:25', '首板', 4135547.2)
    b = blocks.iloc[0]
    assert (b['block'], b['up_all'], b['up_main'], b['main_codes'], b['rank']) == ('人工智能', 16, 1, 'sh600120', 1)


def test_fetch_returns_none_when_api_answers_another_day(api, monkeypatch):
    monkeypatch.setattr(themes.net, 'get_json',
                        lambda url, params: {'status_code': 0, 'data': {'date': '20261203', 'page': {'total': 0}, 'info': []}})
    assert themes.fetch(date(2026, 12, 5)) is None
    assert not themes.record(date(2026, 12, 5), print) and not themes.have(date(2026, 12, 5))


@pytest.mark.parametrize('members', [None, 'absent', []])
def test_missing_concept_members_distinct_from_empty(api, monkeypatch, members):
    item = dict(BLOCKS[0]); item.pop('stock_list')
    if members != 'absent':
        item['stock_list'] = members
    original = themes._get
    monkeypatch.setattr(themes, '_get', lambda ep, params: [item] if ep == 'block_top' else original(ep, params))
    if members == []:
        _, blocks = themes.fetch(DAY)
        assert blocks.iloc[0].up_main == 0
    else:
        with pytest.raises(themes.ThemeError, match='成分'):
            themes.record(DAY, print)
        assert not themes.have(DAY)


def test_fetch_rejects_incomplete_pool(api, monkeypatch):
    monkeypatch.setattr(themes.net, 'get_json', lambda url, params: {
        'status_code': 0, 'data': {'date': params['date'], 'page': {'total': 3}, 'info': STOCKS[:2]}})
    monkeypatch.setattr(themes, 'PAGE', 100)
    with pytest.raises(themes.ThemeError):
        themes.fetch(DAY)


def test_record_writes_files_and_skips_next_time(api):
    assert themes.record(DAY, print)
    saved = pd.read_csv(paths.DATA / 'themes' / f'{DAY}.csv', encoding='utf-8-sig')
    assert saved['reason'].tolist() == ['算力+国资', '算力+国资'] and themes.have(DAY)
    n = len(api)
    assert themes.record(DAY, print) and len(api) == n                # 存过就不再取


def test_record_days_stops_at_first_error_and_keeps_earlier(api, monkeypatch):
    days = [date(2026, 12, 2), date(2026, 12, 3), date(2026, 12, 4)]
    real = themes.fetch
    monkeypatch.setattr(themes, 'fetch', lambda d: real(d) if d == days[0] else (_ for _ in ()).throw(ConnectionError('断了')))
    logs = []
    assert themes.record_days(days, logs.append) == 1
    assert themes.have(days[0]) and not themes.have(days[1]) and not themes.have(days[2])
    assert '断了' in logs[-1]


def test_null_blocks_retries_header_only_archive_but_empty_list_is_confirmed(api, monkeypatch):
    assert themes.record(DAY, print)
    stocks, blocks = themes._paths(DAY)
    original = stocks.read_bytes()
    pd.read_csv(blocks).iloc[:0].to_csv(blocks, index=False)
    real = themes._get
    reply = [None]
    monkeypatch.setattr(themes, '_get', lambda ep, p: reply[0] if ep == 'block_top' else real(ep, p))
    assert themes.record_days([DAY], print) == 0 and not themes.have(DAY)
    assert stocks.read_bytes() == original
    lists = {'first': pd.DataFrame({'code':['sh600120']})}
    themes.annotate(DAY, lists)
    assert lists['first'].reason.iloc[0] == '算力+国资'
    reply[0] = []
    assert themes.record_days([DAY], print) == 1 and themes.have(DAY)
    assert themes.record_days([DAY], print) == 0
def test_membership_uses_rank_streak_and_main_component_height(tmp_path, monkeypatch):
    import pandas as pd
    from ashare import paths, themes, theme_study
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    root = tmp_path / 'themes'
    root.mkdir()
    stocks = pd.DataFrame({'code': ['sh600001','sh600002','sh600003'], 'reason': ['原文','原文2',''],
                           'high_days': ['首板','5天3板','首板']})
    stocks.to_csv(root/'2026-12-04.csv', index=False)
    pd.DataFrame({'rank':[7,2], 'block':['乙','甲'], 'block_code':['B','A'], 'up_main':[5,2],
                  'main_codes':['sh600001','sh600001 sh600002'], 'days':[100,100]}).to_csv(root/'2026-12-04_blocks.csv',index=False)
    labels, _ = theme_study.labels('2026-12-04', {'A': 3})
    assert labels.loc['sh600001'].tolist() == ['前5','至少5家','至少4天','非最高']
    assert labels.loc['sh600002','梯队位置'] == '最高含并列'
    assert (labels.loc['sh600003'] == '不在前20').all()
    lists = {'first': stocks[['code']]}
    themes.annotate('2026-12-04', lists)
    assert lists['first'].iloc[0][['reason','top_concept']].tolist() == ['原文','甲']
    themes.annotate('2026-12-03', lists)
    assert (lists['first'][['reason','top_concept']] == '').all().all()
