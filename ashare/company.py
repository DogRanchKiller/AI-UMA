"""决策页企业披露。只读本地资料与未复权成交价，盘后与修订由页面按选定时点重放。"""
from __future__ import annotations

import csv
import gzip
import json
import math
from collections import defaultdict
from datetime import date

from . import assets, paths


FLOW = {
    'revenue': '营业收入', 'cost': '营业成本', 'interest': '净利息收入', 'fees': '净手续费及佣金',
    'impairment': '信用减值损失（带符号）', 'net': '合并净利润', 'profit': '归母净利润', 'core': '扣非归母',
    'received': '销售收现', 'depositIn': '客户存款与同业存放净增加', 'depositOut': '存放央行与同业净增加',
    'ocf': '经营现金净流量', 'capex': '购建长期资产付现', 'icf': '投资现金净流量', 'fin': '筹资现金净流量',
}
BALANCE = {
    'assets': '总资产', 'liabilities': '总负债', 'equity': '归母权益', 'cash': '货币资金', 'restricted': '受限货币资金',
    'receivable': '应收账款', 'bills': '应收票据', 'stock': '存货', 'payable': '应付账款', 'advance': '合同负债',
    'short': '短期借款', 'due': '一年内到期非流动负债', 'loans': '贷款和垫款总额', 'deposits': '客户存款总额',
    'bad': '不良贷款余额',
}
RATIOS = {
    'shares': '普通股本（股）', 'eps': '基本每股收益（元）', 'bvps': '普通股每股净资产（元）', 'roe': '加权 ROE（%）',
    'nim': '净利息收益率（%）', 'npl': '不良率（%）', 'watch': '关注贷款率（%）', 'late': '逾期贷款率（%）',
    'credit': '信用成本（%）', 'cover': '拨备覆盖率（%）', 'cet': '核心一级资本充足率（高级法，%）',
}


def _closes(day, companies):
    # 只给有原始披露的股票带历史成交价。不可把前复权走势当作历史市值分子。
    prices = {code: {} for code in companies}
    if not prices or not paths.BARS.is_file():
        return prices
    start = min(row['published'] for firm in companies.values() for row in firm['records'])
    with gzip.open(paths.BARS, 'rt', encoding='utf-8-sig', newline='') as stream:
        rows = csv.reader(stream)
        header = next(rows, [])
        d, c, p, v = (header.index(field) for field in ('date', 'code', 'close', 'volume'))
        for row in rows:
            if row and row[c] in prices and start <= row[d] <= day:
                close = float(row[p])
                if math.isfinite(close) and close > 0 and float(row[v]) > 0:
                    prices[row[c]][row[d]] = round(close, 2)
    return prices


def _archive(folder, day, codes, *, cash=False):
    rows = defaultdict(list)
    if cash:
        coverage = json.loads((folder / 'dividends/coverage.json').read_text('utf-8'))
        day = min(day, date.fromisoformat(coverage['end']).isoformat())
    path = folder / ('dividends/events.csv.gz' if cash else 'quality/visible.csv.gz')
    fields = ('net_profit', 'roe', 'eps_ttm', 'gross_margin', 'net_margin', 'revenue', 'cfo_to_profit', 'debt_ratio')
    with gzip.open(path, 'rt', encoding='utf-8-sig', newline='') as stream:
        for row in csv.DictReader(stream):
            code = row['code']
            if code not in codes:
                continue
            published = date.fromisoformat(row['ex_date' if cash else 'published']).isoformat()
            if published > day:
                continue
            if cash:
                amount = float(row['cash'])
                if math.isfinite(amount) and amount > 0:
                    rows[code].append([published, amount])
                continue
            period = date.fromisoformat(row['period']).isoformat()
            if period >= published or not period.endswith(('-03-31', '-06-30', '-09-30', '-12-31')):
                continue
            values = [float(row[k]) if row[k] else None for k in fields]
            rows[code].append([period, published, *(v if v is None or math.isfinite(v) else None for v in values)])
    return dict(rows=rows, end=day)


def build(day: str, stocks=None) -> dict:
    """静态文件最多包含研究日日终已发布的版本；保留旧版本供日内和历史过滤。"""
    end = date.fromisoformat(day).isoformat()
    companies = {}
    for code, firm in json.loads(assets.text('company.json')).items():
        records = [row for row in firm['records'] if row['published'] <= end]
        if records:
            companies[code] = dict(firm, records=records)
    error = ''
    try:
        prices = _closes(end, companies)
    except (OSError, EOFError, csv.Error, ValueError, IndexError):
        prices, error = {}, '本机历史价格读取失败，历史估值未核。'
    result = dict(companies=companies, prices=prices, error=error, flow=FLOW, balance=BALANCE, ratios=RATIOS)
    if not stocks:
        return result
    folder = paths.DATA / 'research/factor-study'
    for key in ('quality', 'cash'):
        try:
            result[key] = _archive(folder, end, stocks, cash=key == 'cash')
        except (OSError, EOFError, csv.Error, ValueError, TypeError, KeyError):
            result[key] = None
    return result
