from datetime import date, datetime
from html import escape
import json
import pandas as pd
import pytest
from ashare import bars, daily, live, paths, patterns, recap, report, trend, web
from helpers import make_bars, trading_days
from test_daily import env, HIST


def test_fate_zero_vs_missing():
    g = dict(level=2,n=6,median=4.57,**dict(zip(recap.FATES,[3,0,2,1,0])))
    s = dict(fate=[g],zb=20)
    assert web._fate(s,None).count('<td>0</td>') == 2
