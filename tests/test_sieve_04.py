from datetime import date, datetime
from html import escape
import json
import pandas as pd
import pytest
from ashare import bars, daily, live, paths, patterns, recap, report, trend, web
from helpers import make_bars, trading_days
from test_daily import env, HIST


def test_unknown_industry_is_not_hottest():
    codes=['sz000001','sz000002','sz000003','sz000004','sz000005']
    zt=pd.DataFrame(dict(code=codes,name=list('甲乙丙丁戊'),industry=[None,None,None,'电力','电力'],boards=1,first_seal='09:25'))
    b=make_bars(codes[0],[10.]*35); f=patterns.signals(patterns.features(b))
    r=recap.build(b.date.max(),f,dict(zt=zt))
    assert r['lists']['first'].code.tolist()[:2] == codes[-2:]
