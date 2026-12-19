from datetime import datetime

import pytest

from ashare import paths, sources, supplement_close as supplement


DAY = '2026-12-17'
STOCKS = {'sh600000': {'name': '浦发银行', 'close': 10.51},
          'sz000001': {'name': '平安银行', 'close': 11.78}}
NOW = datetime.fromisoformat('2026-12-21T08:30:00+08:00')


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(supplement, '_now', lambda: NOW)
    monkeypatch.setattr(sources, 'qq_lines', lambda *_: pytest.fail('禁止联网'))
    return tmp_path / 'supplement-close'


def quotes():
    lines = []
    for code, fields in [('sh600000', ['浦发银行', '600000', '10.41', '10.51', '10.50', '494765']),
                         ('sz000001', ['平安银行', '000001', '11.70', '11.77', '11.75', '1442767'])]:
        row = [''] * 50
        row[1:7] = fields
        row[30] = '20261218161449'
        row[33:35] = ['10.57', '10.36'] if code == 'sh600000' else ['11.80', '11.70']
        lines.append((code, row))
    return lines


def test_adjacent_only_and_exact_identity(offline):
    assert supplement.build(DAY, STOCKS) is None and not offline.exists()
    assert supplement.accept(DAY, STOCKS, quotes(), received=NOW) == 2
    result = supplement.build(DAY, STOCKS)
    assert result['day'] == '2026-12-18' and '腾讯' in result['source']
    assert result['prices'] == {'sh600000': 10.41, 'sz000001': 11.70}
    assert result['changed'] == ['sz000001']
    for day in ['2026-12-16', '2026-12-18', '2026-12-19', '2027-01-04', '../bad']:
        assert supplement.build(day, STOCKS) is None
    for change in [{'name': 'XD平安银'}, {'name': '平安银行 '}, {'close': float('nan')},
                   {'close': 0}, {'code': 'sh600000'}]:
        altered = {**STOCKS, 'sz000001': STOCKS['sz000001'] | change}
        result = supplement.build(DAY, altered)
        assert result['prices'] == {'sh600000': 10.41} and not result['changed']
    path = offline / '2026-12-18.json'
    path.write_bytes(path.read_bytes().replace(b'10.41', b'99.99'))
    assert supplement.build(DAY, STOCKS) is None


@pytest.mark.parametrize('field,bad', [(30, '20261218145959'), (30, '20261217160000'),
                                        (30, '20261218159999'), (2, '600001'), (4, 'nan'),
                                        (3, '12.50'), (6, '-1')])
def test_invalid_batch_does_not_replace_cache(offline, field, bad):
    supplement.accept(DAY, STOCKS, quotes(), received=NOW)
    lines = quotes()
    lines[0][1][field] = bad
    with pytest.raises(ValueError):
        supplement.accept(DAY, STOCKS, lines, received=NOW)
    assert supplement.build(DAY, STOCKS)['prices']['sh600000'] == 10.41


def test_refresh_calls_tencent_only_once_for_the_missing_session(monkeypatch):
    calls = []
    stocks = STOCKS | {'sz300001': {'name': '特锐德', 'close': 12},
                       'sh600001': {'name': '*ST测试', 'close': 1}}

    def fetch(codes):
        calls.append(codes)
        return quotes()

    monkeypatch.setattr(sources, 'qq_lines', fetch)
    for day in ['2026-12-16', '2026-12-18', '2026-12-21']:
        supplement.refresh(day, stocks)
    assert not calls
    assert '2 只' in supplement.refresh(DAY, stocks)
    assert '已有' in supplement.refresh(DAY, stocks)
    assert calls == [['sh600000', 'sz000001']]


def test_failed_refresh_is_not_repeated(monkeypatch):
    monkeypatch.setattr(sources, 'qq_lines', lambda codes: quotes()[:1])
    assert '失败' in supplement.refresh(DAY, STOCKS)
    monkeypatch.setattr(sources, 'qq_lines', lambda *_: pytest.fail('重复请求'))
    assert '已尝试' in supplement.refresh(DAY, STOCKS)
    assert supplement.build(DAY, STOCKS) is None


def test_holiday_and_auction_cutoff(monkeypatch):
    monkeypatch.setattr(supplement, '_now', lambda: NOW.replace(hour=9, minute=15))
    assert '已过' in supplement.refresh(DAY, STOCKS)
    lines = quotes()
    for _, row in lines:
        row[30] = '20261008160000'
    lines[1][1][1] = 'XD平安银'
    assert supplement.accept('2026-09-30', STOCKS, lines, received=NOW) == 1
    result = supplement.build('2026-09-30', STOCKS)
    assert result['day'] == '2026-10-08' and result['prices'] == {'sh600000': 10.41}
