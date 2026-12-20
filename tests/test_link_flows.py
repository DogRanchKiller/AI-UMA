import gzip
import json
from types import SimpleNamespace

import pytest

from ashare import link_flows as flows


DAY = '2026-12-16'
STAMP = '2026-12-17T00:47:24+08:00'


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    class Clock(flows.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 17, 10, 30, tzinfo=flows.BJ).astimezone(tz)

    monkeypatch.setattr(flows, 'datetime', Clock)
    monkeypatch.setattr(flows.paths, 'DATA', tmp_path)
    monkeypatch.setattr(flows.requests, 'get', lambda *a, **kw: pytest.fail('意外联网'))


def archive(day, label='东财', date_in_csv=None):
    folder = flows.paths.DATA / 'daily' / day
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'source.txt').write_text(label, encoding='utf-8')
    (folder / 'market.csv').write_text(
        'code,name,close,amount,net_main,trade_date\n' + ''.join(
            f'{code},{name},10,100000,{value},{date_in_csv or day}\n' for code, name, value in [
                ('sh600000', '浦发银行', '50'), ('sz000001', '平安银行', '-50'),
                ('sz000002', '万科A', '0'), ('sh600001', '*ST样本', '10'),
                ('sh600002', '样本甲', '100001'), ('sh600003', '样本乙', 'inf')]), encoding='utf-8')


def sample():
    rank = {'sh600000': ['10', '100', '10', '-0.5', '', '浦发银行'],
            'sz000001': ['10', '100', '10', '-1', '', '平安银行'],
            'sz000002': ['10', '100', '10', '0', '', '万科A'],
            'sh600001': ['10', '100', '10', '0.3', '', '*ST样本'],
            'sh600002': ['10', '100', '10', '-1', '', '样本甲'],
            'sh600003': ['10', '100', '10', 'NaN', '', '样本乙']}
    return dict(rank=dict(status=200, start=STAMP, rows=rank, total=len(rank)),
                quotes=dict(status=200, start=STAMP, rows={'sh600000': ['20261216151000']}),
                industry=dict(status=200, start=STAMP, total=1,
                              rows={'pt1': ['11', '20', '40', '5', None, '银行']}),
                flow=dict(status=200, start=STAMP, today=99999,
                          rows=[dict(date=d, price=10, mainNetIn=-5000) for d in
                                ('2026-12-14', '2026-12-15', DAY)]))


def write_probe(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(json.dumps(data).encode()))
    return path


def test_directions_units_and_scope(tmp_path):
    archive(DAY, flows.sources.SINA_SOURCE)
    write_probe(tmp_path / 'review/p0-1217/pc-probe.json.gz', sample())
    result = flows.run(DAY)
    json.dumps(result, allow_nan=False)
    batches = result['sources']
    assert 'eastmoney' not in batches
    assert batches['sina']['count'] == 3
    rank = batches['tencent_rank']
    assert rank['day'] is None and rank['reference_day'] == DAY and not rank['live_eligible']
    assert rank['unit_checked']
    assert rank['rows']['sh600000']['net_yuan'] == -5000
    assert batches['tencent_industry']['rows']['pt1']['net_yuan'] == 50000
    assert batches['tencent_daily']['rows']['sh600000']['net_yuan'] == -5000
    assert result['comparison']['raw_rank']['pairs'] == 5
    checked = result['comparison']['tencent_rank']
    assert (checked['pairs'], checked['same'], checked['opposite'], checked['zero']) == (3, 1, 1, 1)
    assert checked['opposite_rate'] == .5
    assert result['continuity']['tencent_daily']['outflow'] == ['sh600000']


def test_rejected_amount_stays_out_of_continuity(tmp_path):
    archive(DAY)
    data = sample()
    data['flow']['rows'][-1]['mainNetIn'] = -1000000
    result = flows.run(DAY, probe=write_probe(tmp_path/'flow.gz',data))
    assert result['comparison']['tencent_daily']['rejected'] == 1
    assert result['continuity']['tencent_daily']['comparable'] == 0


def test_continuity_never_bridges_sources_or_missing_days():
    archive('2026-12-11')
    archive('2026-12-14')
    archive(DAY)
    assert not flows.run(DAY)['continuity']['eastmoney']['comparable']
    archive('2026-12-15', flows.sources.EM_SINA_SOURCE)
    assert not flows.run(DAY)['continuity']['eastmoney']['comparable']
    archive('2026-12-15')
    group = flows.run(DAY)['continuity']['eastmoney']
    assert group['comparable'] == 3 and group['inflow'] == ['sh600000'] and group['outflow'] == ['sz000001']
    archive(DAY, date_in_csv='2026-12-15')
    assert not flows.run(DAY)['sources']
    archive(DAY, flows.sources.QQ_SOURCE)
    assert not flows.run(DAY)['sources']


def test_bad_time_or_probe_cannot_override_archive(tmp_path):
    archive(DAY)
    data = sample()
    data['quotes']['rows']['sh600000'][0] = '20261216145959'
    data['flow']['rows'].append(dict(date=DAY, price=10, mainNetIn=5000))
    path = write_probe(tmp_path / 'sample.gz', data)
    result = flows.run(DAY, probe=path)
    assert list(result['sources']) == ['eastmoney'] and not result['comparison']
    path.write_bytes(b'bad')
    assert 'probe' in flows.run(DAY, probe=path)['gaps']
    with pytest.raises(ValueError):
        flows.run('20261216')


def test_mismatched_price_and_turnover_excluded(tmp_path):
    archive(DAY)
    data = sample()
    data['rank']['rows']['sz000002'][0] = '10.01'
    data['rank']['rows']['sz000001'][2] = '11'
    result = flows.run(DAY, probe=write_probe(tmp_path / 'sample.gz', data))
    comparison = result['comparison']['tencent_rank']
    assert comparison['rejected'] == 2 and comparison['opposite'] == 1 and comparison['opposite_rate'] == 1


def test_qq_rank_scale_conflict_isolated(tmp_path):
    archive(DAY)
    data = sample()
    data['rank']['rows']['sh600000'][3] = '-5000'
    result = flows.run(DAY, probe=write_probe(tmp_path / 'sample.gz', data))
    assert '换算' in result['gaps']['tencent_rank']
    assert 'tencent_rank' not in result['sources']
    assert set(result['comparison']) == {'tencent_daily'}
    assert 'tencent_industry' in result['sources']


STOCK = '''<table><tr><th>股票代码</th><th>股票简称</th><th>净额(元)</th></tr>
<tr><td><a>000001</a></td><td>平安银行</td><td>-1,100.20万</td></tr>
<tr><td>600000</td><td>浦发银行</td><td>--</td></tr>
<tr><td>300750</td><td>宁德时代</td><td>10亿</td></tr></table>'''
SECTOR = '<table><tr><th>行业</th><th>净额（亿）</th></tr><tr><td>银行</td><td>2.31</td></tr></table>'


def test_ths_headers_units_and_invalid_rows():
    result = flows.parse_ths(STOCK, 'stock')
    assert result['invalid'] == 1 and result['count'] == 1
    assert result['rows']['sz000001']['net_yuan'] == -11002000
    assert flows.parse_ths(SECTOR, 'industry')['rows']['银行']['net_yuan'] == 231000000
    for html in ('<html>拒绝访问</html>', SECTOR.replace('2.31', '2万'), SECTOR.replace('（亿）', '')):
        with pytest.raises(ValueError):
            flows.parse_ths(html, 'industry')


def test_online_sources_isolated_without_trading_timestamps(monkeypatch):
    calls = []

    def get(url, **kwargs):
        assert kwargs['allow_redirects'] is False
        calls.append(url)
        if url == flows.QQ:
            row = dict(code='sh600000', name='浦发银行', zxj='10', turnover='20', volume='100', zljlr='-4')
            return SimpleNamespace(status_code=200, json=lambda: dict(data=dict(total=50, rank_list=[row])))
        if url.endswith('/hyzjl/'):
            return SimpleNamespace(status_code=403)
        html = STOCK if url.endswith('/ggzjl/') else SECTOR.replace('行业', '概念')
        return SimpleNamespace(status_code=200, content=html.encode('gb18030'))

    monkeypatch.setattr(flows.requests, 'get', get)
    result = flows.run('2026-12-17', online=True)
    assert len(calls) == len(set(calls)) == 4
    assert result['gaps']['ths_industry'] == 'HTTP 403'
    assert set(result['sources']) == {'tencent_online', 'ths_stock', 'ths_concept'}
    assert result['sources']['tencent_online']['rows']['sh600000']['net_yuan'] == -40000
    assert all(not b['live_eligible'] and b['day'] is None for b in result['sources'].values())
    assert not result['comparison'] and not result['continuity']
    flows.run(DAY, online=True)
    assert len(calls) == 4
