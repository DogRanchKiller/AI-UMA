"""收盘挂单、次日原价撮合、不可成交及事务重放。所有账本与样本均在 tmp_path。"""
import csv
import json
import sqlite3
from pathlib import Path
from runpy import run_path

import pytest

T = run_path(str(Path(__file__).resolve().parents[1] / 'scripts/16_paper_trade.py'))
FRI, MON, TUE = '2026-11-20', '2026-11-23', '2026-11-24'
STOCK = 'sh601963'


def write_bars(folder, code, rows):
    with (folder / f'{code}.csv').open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['date','code','open','close','volume','adj_factor'])
        for day, op, close, volume, factor in rows:
            writer.writerow([day,code,op,close,volume,factor])


def signal(folder, day=FRI, gate=True):
    (folder/'signal.json').write_text(json.dumps(dict(date=day, risk_on=gate,
        buy=[dict(code=STOCK, name='重庆银行', weight_pct=100)])),encoding='utf8')


@pytest.fixture
def market(tmp_path):
    for c in [T['BENCH'], T['REFERENCE']]:
        write_bars(tmp_path,c,[(FRI,100,101,1,1),(MON,102,111,1,1),(TUE,106,109,1,1)])
    write_bars(tmp_path,STOCK,[(FRI,9.7,10,1,1),(MON,10.5,11,1,1),(TUE,11.1,10,1,1)])
    signal(tmp_path)
    def run(day, **kw):
        return T['run'](day,raw=tmp_path,signal_path=tmp_path/'signal.json',book=tmp_path/'book',capital=10000,**kw)
    return run


def test_queue_next_open_before_new_gate_and_repeated_runs(tmp_path, market):
    first = market(FRI)
    assert first['cash'] == 10000 and first['buys'] == [] and first['pending_signal_date'] == FRI
    signal(tmp_path, MON, False)
    trade, = market(MON)['buys']
    assert (trade['signal_date'],trade['execution_date'],trade['open_price'],trade['shares']) == (FRI,MON,10.5,900)
    assert trade['price'] == pytest.approx(10.5105) and trade['slippage'] == 9.45
    repeat = market(MON)
    assert repeat['pending_signal_date'] == MON and repeat['buys'] == [trade]
    assert market(MON, advice=True) == repeat
    assert repeat['cash'] == round(10000 - trade['amount'] - trade['fee'], 2)
    result = market(TUE)
    sold, = result['sells']
    assert result['cash'] == pytest.approx(10000 + sold['realized_pnl']) and not result['positions']
    assert sold['benchmark_return_pct'] == pytest.approx(100*(106/102-1))
    assert sold['return_pct'] == pytest.approx(100*sold['realized_pnl']/(trade['amount']+trade['fee']))
    with sqlite3.connect(tmp_path/'book/next_open.sqlite3') as db:
        persisted, = db.execute('select report from days where day=?',(MON,)).fetchone()
        assert json.loads(persisted)['buys'] == [trade]


@pytest.mark.parametrize('monday', [[],[(MON,10.2,10,0,1)],[(MON,11,11,1,1)],[(MON,'nan',11,1,1)]])
def test_missing_halt_or_limit_never_delays_fill(tmp_path,market,monday):
    write_bars(tmp_path,STOCK,[(FRI,9.8,10,1,1),*monday,(TUE,10,10,1,1)])
    market(FRI)
    result = market(MON)
    assert not result['buys'] and not result['pending_signal_date'] and result['notes']
    assert market(TUE)['cash'] == 10000


def test_missed_open_and_late_first_signal(tmp_path,market):
    market(FRI)
    result = market(TUE)
    assert not result['buys'] and '错过' in ''.join(result['notes'])
    with pytest.raises(ValueError, match='倒序'):
        market(MON)
    assert T['run'](MON,raw=tmp_path,signal_path=tmp_path/'signal.json',book=tmp_path/'fresh',advice=True)['pending_signal_date'] is None
    assert not (tmp_path/'fresh').exists()


def test_calendar_gap_and_factor_change_roll_back(tmp_path,market):
    market(FRI)
    write_bars(tmp_path,T['BENCH'],[(FRI,100,101,1,1),(TUE,106,109,1,1)])
    with pytest.raises(ValueError,match='日历'):
        market(TUE)
    write_bars(tmp_path,T['BENCH'],[(FRI,100,101,1,1),(MON,102,111,1,1),(TUE,106,109,1,1)])
    market(MON)
    write_bars(tmp_path,STOCK,[(FRI,9.7,10,1,1),(MON,10.5,11,1,1),(TUE,5.4,5,1,2)])
    with pytest.raises(ValueError,match='持仓跨除权'):
        market(TUE)
    with sqlite3.connect(tmp_path/'book/next_open.sqlite3') as db:
        assert db.execute('select max(day) from days').fetchone() == (MON,)


def test_advice_and_legacy_book_are_read_only(tmp_path,market):
    market(FRI)
    db = tmp_path/'book/next_open.sqlite3'
    snapshot = db.read_bytes()
    assert len(market(MON,advice=True)['buys']) == 1
    assert db.read_bytes() == snapshot
    marker = tmp_path/'book/account.json'
    marker.write_bytes(b'legacy')
    with pytest.raises(ValueError,match='旧收盘账本'):
        market(MON)
    assert marker.read_bytes() == b'legacy' and db.read_bytes() == snapshot


def test_force_cannot_write_and_expired_scores_cannot_queue(tmp_path, market):
    with pytest.raises(ValueError, match='只允许'):
        market(FRI, force=True)
    assert not (tmp_path/'book').exists()
    path = tmp_path/'signal.json'
    data = json.loads(path.read_text('utf8'))
    data['score_date'] = '2026-10-01'
    path.write_text(json.dumps(data), 'utf8')
    dates = [f'2026-10-{i:02}' for i in range(1, 21)] + [FRI]
    assert T['candidate'](path, FRI, dates, False)[0] is None


def test_malformed_current_signal_does_not_cancel_pending(tmp_path,market):
    market(FRI)
    (tmp_path/'signal.json').write_text('{','utf8')
    assert len(market(MON)['buys']) == 1


def test_cli_replay_and_advice_return_booked_day(tmp_path, market, capsys, monkeypatch):
    from datetime import datetime, timezone

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 25, 8, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setitem(T['main'].__globals__, 'datetime', Clock)
    market(FRI)
    signal(tmp_path, MON, False)
    args = ['--as-of', MON, '--paper-dir', str(tmp_path/'book'), '--json']
    reports = []
    for extra in ([], [], ['--advice']):
        assert T['main'](args + extra, raw=tmp_path, signal_path=tmp_path/'signal.json') == 0
        report = json.loads(capsys.readouterr().out)
        report.pop('mode')
        reports.append(report)
    with sqlite3.connect(tmp_path/'book/next_open.sqlite3') as db:
        saved, = db.execute('select report from days where day=?', (MON,)).fetchone()
    assert len(reports[0]['buys']) == 1
    assert reports == [json.loads(saved)] * 3


def test_sell_limit_keeps_shares_and_cash(tmp_path,market):
    market(FRI)
    signal(tmp_path, MON, False)
    bought = market(MON)
    write_bars(tmp_path,STOCK,[(FRI,9.7,10,1,1),(MON,10.5,11,1,1),(TUE,9.9,10,1,1)])
    held = market(TUE)
    assert not held['sells'] and held['cash'] == bought['cash']
    assert held['positions'][0]['shares'] == bought['positions'][0]['shares']
