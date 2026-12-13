"""长期配置的离线截面；页面生成时不请求行情，不读写账户。"""
import json
from datetime import date

from . import assets


def build(day: str) -> dict:
    """截至 day 日终的历史样本。分红发放日是约定日期，不是实盘到账凭据。"""
    day = date.fromisoformat(day).isoformat()
    funds = []
    for fund in json.loads(assets.text('allocation.json')):
        fund['rows'] = [r for r in fund['rows'] if r[0] <= day]
        if len(fund['rows']) < 2:
            continue
        fund['dividends'] = [d for d in fund['dividends'] if d[1] <= day]
        fund['pcf'] = [p for p in fund['pcf'] if p[0] <= day]
        fund['weights'] = [w for w in fund['weights'] if w['known'] <= day]
        funds.append(fund)
    return {'day': day, 'funds': funds}
