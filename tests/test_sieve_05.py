from datetime import date, datetime
from html import escape
import json
import pandas as pd
import pytest
from ashare import bars, daily, live, paths, patterns, recap, report, trend, web
from helpers import make_bars, trading_days
from test_daily import env, HIST


@pytest.mark.parametrize('at',[20261204, 'bad', '2026-99-88 25:89'])
def test_status_bad_clock(env,at):
    state = {k:dict(result=v,at='2026-12-07 15:40',msg='样本') for k,v in [('close','ok'),('online','error'),('backup','skip')]}
    state['close']['at']=at
    (paths.DATA/'status.json').write_text(json.dumps(state),encoding='utf8')
    daily.write_history_page()
    html=(paths.REPORTS/'历史.html').read_text(encoding='utf8')
    assert '盘后复盘<small>15:40，18:00 补跑</small></td><td class="code">—</td>' in html
    assert '完成</span>' in html and '出错</span>' in html and '跳过</span>' in html
