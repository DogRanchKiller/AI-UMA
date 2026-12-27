import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from ashare import research_context as context


DAY = '2026-12-18'


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(context.paths, 'DATA', tmp_path)
    monkeypatch.setattr(context.overseas, '_now', lambda: datetime.fromisoformat('2026-12-19T12:00:00+08:00'))
    (tmp_path / 'overseas').mkdir()
    (tmp_path / 'overseas/us.INX.csv').write_text(
        'date,open,close\n2026-12-16,100,100\n2026-12-17,100,101\n2026-12-18,101,198\n')
    (tmp_path / 'overseas/hkHSI.csv').write_text(
        'date,open,close\n2026-12-17,100,100\n2026-12-18,100,99\n')
    title = '2026年11月份居民消费价格同比下降0.2%'
    payload = {
        context._NBS: (f'<a href="./202612/t20261221_2.html" title="{title}">'
                       f'<a href="./202612/t20261209_1.html" title="{title}">'),
        context._NBS + '202612/t20261209_1.html': (
            f'<meta name="ArticleTitle" content="{title}"><meta name="PubDate" content="2026/12/09 09:30">'
            '2026年11月份，全国居民消费价格同比下降0.2%。'),
        context._SHIBOR: json.dumps(dict(head=dict(rep_code='200'), data=dict(showDateCN='2026-12-18 11:00'),
                                         records=[dict(termCode='1W', shibor='1.2300'),
                                                  dict(termCode='O/N', shibor='1.1100')])),
    }

    def get(url, **kwargs):
        assert url in payload
        return SimpleNamespace(status_code=200, content=payload[url].encode())

    monkeypatch.setattr(context.requests, 'get', get)
    monkeypatch.setattr(context.requests, 'post', lambda *a, **kw: pytest.fail('意外请求历史接口'))
    return payload


def test_offline_as_of_and_integrity(archive, monkeypatch, tmp_path):
    lines = context.collect(DAY)
    text = '\n'.join(lines)
    assert '12-17 腾讯 · 美东收盘 · 标普500 +1.00%' in text
    assert 'A 股收盘后 · 恒指 -1.00%' in text
    assert '隔夜 1.1100%，一周 1.2300%' in text
    assert '12-09 发布 · 2026-11 CPI 同比 -0.2%' in text
    monkeypatch.setattr(context.requests, 'get', lambda *a, **kw: pytest.fail('回读联网'))
    (tmp_path / 'overseas/us.INX.csv').write_text('')
    assert context.read(DAY) == lines
    folder = tmp_path / 'research-evidence' / DAY / 'context'
    (folder / 'shibor.json').write_text(archive[context._SHIBOR].replace('1.2300', '9.9900'))
    assert '隔夜' not in ''.join(context.read(DAY))
    assert context.read('2026-12-17') == []


def test_month_end_pmi_on_second_page(archive, tmp_path, monkeypatch):
    archive[context._NBS] += 'createPageHTML(67, 0, "index", "html");'
    title = '2026年11月中国采购经理指数运行情况'
    archive[context._NBS + 'index_1.html'] = f'<a href="./202611/t20261130_3.html" title="{title}">'
    archive[context._NBS + '202611/t20261130_3.html'] = (
        f'<meta name="ArticleTitle" content="{title}"><meta name="PubDate" content="2026/11/30 09:30">'
        '11月份，制造业采购经理指数（PMI）为49.4%，新订单指数为49.4%。')
    lines = context.collect(DAY)
    assert '2026-11 制造业 PMI 49.4' in ''.join(lines)
    monkeypatch.setattr(context.requests, 'get', lambda *a, **kw: pytest.fail('回读联网'))
    assert context.read(DAY) == lines
    (tmp_path / 'research-evidence' / DAY / 'context/releases-2.html').write_bytes(b'')
    text = ''.join(context.read(DAY))
    assert '制造业 PMI' not in text and 'CPI 同比 -0.2%' in text


def test_wrong_day_future_and_unavailable_close(archive, monkeypatch):
    archive[context._SHIBOR] = archive[context._SHIBOR].replace(DAY, '2026-12-17')
    article = context._NBS + '202612/t20261209_1.html'
    archive[article] = archive[article].replace('2026/12/09', '2026/12/21')
    monkeypatch.setattr(context.overseas, '_now', lambda: datetime.fromisoformat('2026-12-18T16:00:00+08:00'))
    assert context.collect('2026-12-21') == []
    text = ''.join(context.collect(DAY))
    assert 'CPI 同比' not in text and '隔夜' not in text and '恒指 -' not in text
    assert '标普500 +1.00%' in text


@pytest.mark.parametrize('rows,valid', [
    ('2026-12-17,,,,,,1.2751,1.29', True),
    ('2026-12-16,,,,,,1.256,1.289', False),
    ('2026-12-17,,,,,,1.2751,1.29\r\n2026-12-17,,,,,,1.31,1.32', False),
    ('2026-12-17,,,,,,1.2751,', False),
])
def test_history_matches_exactly_one_day(archive, monkeypatch, tmp_path, rows, valid):
    history = dict(head=dict(rep_code='200'), data=dict(
        columns=['date', 'open', 'high', 'low', 'close', 'volume', 'O/N', '1W'],
        graphs=[dict(gid='O/N'), dict(gid='1W')], csv='2026-12-18,,,,,,1.316,1.331\r\n' + rows))

    def post(url, **kwargs):
        assert url == context._SHIBOR_HISTORY
        return SimpleNamespace(status_code=200, content=json.dumps(history).encode())

    monkeypatch.setattr(context.requests, 'post', post)
    day = '2026-12-17'
    lines = context.collect(day)
    monkeypatch.setattr(context.requests, 'post', lambda *a, **kw: pytest.fail('回读联网'))
    assert context.read(day) == lines
    text = ''.join(lines)
    assert '1.316' not in text and '1.1100' not in text
    if valid:
        assert '12-17 历史报价 · Shibor 隔夜 1.2751%，一周 1.2900%' in text
        file = tmp_path / 'research-evidence' / day / 'context/shibor-history.json'
        file.write_bytes(file.read_bytes().replace(b'1.2751', b'1.2752'))
        assert '隔夜' not in ''.join(context.read(day))
    else:
        assert '隔夜' not in text and 'Shibor' in text
