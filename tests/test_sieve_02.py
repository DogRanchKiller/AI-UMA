from datetime import date, datetime
from html import escape
import json
import pandas as pd
import pytest
from ashare import bars, daily, live, paths, patterns, recap, report, trend, web
from helpers import make_bars, trading_days
from test_daily import env, HIST


def test_history_pool_badge_uses_pool_evidence(env):
    src = '主力资金覆盖 0/3190 只，市场和行业合计没取到'
    d=paths.day_dir(HIST[-1]); d.mkdir(parents=True)
    def row(source, missing):
        (d/'summary.json').write_text(json.dumps(dict(source=source,pool_missing=missing,zt=12)),encoding='utf8')
        return web._hist_table(daily.history_rows())
    assert '池子不全' not in row(src,[])
    assert '池子不全' in row('', ['zb'])
