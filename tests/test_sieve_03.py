from datetime import date, datetime
from html import escape
import json
import pandas as pd
import pytest
from ashare import bars, daily, live, paths, patterns, recap, report, trend, web
from helpers import make_bars, trading_days
from test_daily import env, HIST


def test_suspended_card_cannot_claim_today_limit():
    days=trading_days(40); code='sh600001'; b=make_bars(code,[10.]*38+[11.],days=days[:-1]); f=patterns.signals(patterns.features(b))
    r=recap.build(days[-1],f,{},previous=days[-2]); assert r['fate'].fate.tolist()==['停牌或缺行情']
    k=trend.cards(b,[code],days[-1])[code]
    # 前一日收于涨停。JS 只可在有报告日 K 线时把该涨停说成「今天」。
    assert k.get('stale') and k['d'][-1]==days[-2][5:]
    assert 'k.stale' in web.CARD_SCRIPT
