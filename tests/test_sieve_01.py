from datetime import date, datetime
from html import escape
import json
import pandas as pd
import pytest
from ashare import bars, daily, live, paths, patterns, recap, report, trend, web
from helpers import make_bars, trading_days
from test_daily import env, HIST, _snap


def test_old_summary_with_real_fates(env, monkeypatch):
    day = date.fromisoformat(HIST[-1]); previous = date.fromisoformat(HIST[-2])
    d = paths.day_dir(day); d.mkdir(parents=True)
    b = bars.load(); code = 'sz000001'
    b.loc[(b.code == code) & (b.date == str(previous)), ['high','close']] = 11.
    bars.save(b)
    zt = pd.DataFrame([dict(code=code, name='甲', industry='电力', boards=1)])
    for dt,k,frame in [(previous,'zt',zt),(day,'yzt',zt.assign(y_boards=1,pct=0))]:
        p = paths.day_dir(dt); p.mkdir(exist_ok=True); frame.to_csv(p/f'{k}.csv', index=False)
    summary = dict(day=str(day),zt=0,zb=0,dt=0,mood='不明',y_zt=1,top_boards=0,up=0,down=0,amount=2)
    (d/'summary.json').write_text(json.dumps(summary),encoding='utf8')
    monkeypatch.setattr(daily,'ensure_bars',lambda _:b)
    monkeypatch.setattr(daily,'take_snapshot',lambda **kw: (_snap(day), '东财'))
    monkeypatch.setattr(daily.sources,'trade_days',lambda *_:[previous,day]); monkeypatch.setattr(daily,'_request_refresh',lambda:None)
    daily.backfill(1)
    md = (paths.REPORTS/f'{day}.md').read_text(encoding='utf8')
    assert '没有昨日涨停样本' not in md and '| 甲 | sz000001' in md
    assert 'id="fate"' in (paths.REPORTS/f'{day}.html').read_text(encoding='utf8')
