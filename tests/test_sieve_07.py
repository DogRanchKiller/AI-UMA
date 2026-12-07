from datetime import date, datetime
from html import escape
import json
import pandas as pd
import pytest
from ashare import bars, daily, live, paths, patterns, recap, report, trend, web
from helpers import make_bars, trading_days
from test_daily import env, HIST


def test_display_small_flow_in_actual_units():
    assert report._yi(-35124) == '-3.51万'
