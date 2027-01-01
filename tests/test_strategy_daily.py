from datetime import datetime
from types import SimpleNamespace

import pytest

from ashare import ai_relay, day_status, evo_store, evolution, paths, research_followup, strategy_daily
from test_evo_market import _close, _write


def evening(day):
    return datetime.fromisoformat(day+'T21:40:04+08:00')


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'HOME', tmp_path)
    monkeypatch.setattr(paths, 'DATA', tmp_path/'data')
    monkeypatch.setattr(paths, 'DAILY', paths.DATA/'daily')
    for name in ('core_only','private_jobs','formal','independent','unified','research_jobs'):
        (tmp_path/f'{name}_enabled').touch()
    monkeypatch.setattr(ai_relay, 'settings', lambda: pytest.fail('不允许调用中转'))
    monkeypatch.setattr(day_status, 'close_check', lambda day:(True,''))
    clock = SimpleNamespace(at=evening('2026-12-28'))
    monkeypatch.setattr(strategy_daily,'datetime', SimpleNamespace(now=lambda tz:clock.at))
    book = evo_store.Book()
    day = '2026-12-24'
    book.reports[day] = dict(day=day, close=day, tags=[])
    spec = dict(id='S402', name='本地实验', reason='成交额',
                rule=dict(pool='first', ranges={'amount':[1e8,1e13]}, rank='amount', top=1, hold=1))
    evolution._register(book, spec, book.reports[day], '本机规则', evening(day), [])
    book.save(evening(day), '收盘', ['登记'])
    return clock


def test_only_current_session_and_existing_version(home,monkeypatch):
    original = evo_store.Book().head
    assert not strategy_daily.advance('2026-12-25')
    assert not strategy_daily.advance('2026-12-28')
    home.at = evening('2026-12-26')
    assert not strategy_daily.advance('2026-12-26')
    assert evo_store.Book().head == original
    for day in ('2026-12-28','2026-12-29','2026-12-30'):
        folder = _close(day)
        _write(folder/'source.txt','东财')
        _write(folder/'market.csv','code,name,open,close,preclose,pct,trade_date,industry,amount,net_main\n'+''.join(
            f'sh60000{i},{name},10,10,10,0,{day},银行,600000000,0\n' for i,name in enumerate('甲乙丙丁')))
        home.at = evening(day)
        if day=='2026-12-28':
            with monkeypatch.context() as mp:
                mp.setattr(paths,'enabled',lambda k:k!='research_jobs')
                assert not strategy_daily.advance(day)
            assert evo_store.Book().head == original
        assert strategy_daily.advance(day)
        head = evo_store.Book().head
        assert strategy_daily.advance(day) and evo_store.Book().head == head
    book = evo_store.Book()
    assert len(book.log)==4 and len(book.versions)==len(book.reports)==1
    version, = book.versions.values()
    assert not version['active'] and not version['independent'] and not version['forward']
    row, = version['training']
    assert row['signal']['day']=='2026-12-28' and row['end']=='2026-12-30'
    report = strategy_daily.status(day,home.at)
    assert '2026-12-25 起' in report['策略进化'] and '1/0/0' in report['策略进化']
    assert '缺原始' in report['R21']
    assert report['当日实验已接续'] and not report['当日实验已核']
    assert report['当日实验输入缺口']==book.log[-1]['gaps']
    assert all(gap in report['策略进化'] for gap in book.log[-1]['gaps'])
    before = strategy_daily.status(day,home.at.replace(hour=20))
    assert not before['当日实验已接续'] and '截至 2026-12-29' in before['策略进化']
    assert '历史/独立/前向 0/0/0' in before['策略进化']
    with pytest.raises(ValueError,match='只读'):
        evo_store.Book(as_of=home.at).save(home.at,'晚间',['不得追加'])


def test_skipped_and_missing_sessions_are_not_batches(home,monkeypatch):
    monkeypatch.setattr(research_followup,'_records',lambda now:[
        dict(day='2026-12-18',observed=0,timely=True,skipped=[]),
        dict(day='2026-12-23',observed=3,timely=True,skipped=['2026-12-21','2026-12-22'])])
    report = strategy_daily.status('2026-12-28',home.at)
    assert '缺 3 个交易日' in report['R21'] and '观察 3 日含跳过 2 日' in report['R21']
    assert '缺 2 个交易日' in report['策略进化']
    assert not report['当日实验已核']
    book = evo_store.Book()
    book.save(home.at,strategy_daily.PHASE,['已核对，未新增批次'],gaps=[])
    assert strategy_daily.status('2026-12-28',home.at)['当日实验已核']
    assert not strategy_daily.status('2026-12-29',evening('2026-12-29'))['当日实验已核']
