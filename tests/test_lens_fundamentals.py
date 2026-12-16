import json

from ashare import assets, lens_fundamentals


def section(item, title):
    return next(table for table in item['tables'] if table['title'] == title)


def test_company_disclosures_at_research_day():
    firms = json.loads(assets.text('company.json'))
    desk = dict(day='2026-12-11', company=dict(companies=firms),
                stocks={c: dict(name=f['name'], close=50) for c, f in firms.items()})
    result = lens_fundamentals.build({}, desk)
    assert result['title'] == '3 家可逐项核对三表'
    bank = result['byCode']['sh600036']
    bank_rows = dict(section(bank, '三表交叉核对')['rows'])
    assert bank_rows['核心一级资本充足率'].endswith('%')
    assert '存货周转天数' not in bank_rows
    assert any('浦发银行' in row[0] for row in section(bank, '行业披露')['rows'])
    maotai = result['byCode']['sh600519']
    assert dict(section(maotai, '三表交叉核对')['rows'])['应收账款周转天数'].endswith('天')
    events = section(maotai, '事件进度与股东回报')['rows']
    assert [r[2] for r in events if r[1] == '2026 年中期分红'] == ['董事会通过']
    assert any('实际到账未核' in r[3] for r in events)
    assert '2025 年度含税股息 / 现价' in dict(maotai['metrics'])
    json.dumps(result, allow_nan=False)


def test_history_uses_only_disclosures_before_close_and_effective_shares():
    annual = dict(type='财报', period='2024-12-31', published='2025-03-10', version=1,
                  data=dict(profit=10, shares=1000), prior={})
    revision = dict(annual, version=2, published='2025-03-13', time='14:00', data=dict(profit=20, shares=1000))
    capital = dict(type='公告', title='股份变更', period='2025-03-12', published='2025-03-11',
                   version=1, shares=500, effective='2025-03-12', stage='已披露')
    firm = dict(kind='周期制造', unit='千元', records=[revision, annual, capital])
    prices = {'2025-03-10': 120, '2025-03-11': 120, '2025-03-12': 120, '2025-03-13': 120,
              '2025-03-14': 800}
    desk = dict(day='2025-03-14', stocks={'a': dict(close=120)},
                company=dict(companies={'a': firm}, prices={'a': prices}))
    item = lens_fundamentals.build({}, desk)['byCode']['a']
    # 收盘可用倍数依次为 12、6、3。首日披露时刻未知，研究当日不进历史。
    assert section(item, '历年可见估值')['rows'] == [
        ['2025', '2025-03-11', '2025-03-13', 3, '4.50倍', '6.00倍', '9.00倍', '33.33%']]
    assert section(item, '固定收盘价的敏感情景')['rows'][1] == ['+0%', '40.00元', '3.00倍']
    assert dict(section(item, '三表交叉核对')['rows'])['存货周转天数'] == '未核'


def test_estimates_peers_and_missing_event_coverage():
    day = '2026-11-02'
    quotes = {c: dict(close=10, industry='机械') for c in 'abcdef'}
    quotes['d']['industry'] = '银行'
    values = {c: dict(pe=i, peSource='腾讯') for i, c in enumerate('abcde', 1)}
    values['c']['pe'] = -3
    values['e']['peSource'] = '新浪财报估算'
    feed = dict(day=day, start='2026-10-27', values=values,
                reports={'e': dict(period='2026-09-30', published='2026-11-03', ttm=2)},
                news={'a': dict(rows=[dict(day=day, title='分红预案'), dict(day='2026-11-03', title='派发')]),
                      'b': dict(rows=[])})
    desk = dict(day=day, stocks=quotes, feed=feed, candidates=list(quotes))
    details = lens_fundamentals.build({}, desk)['byCode']
    metrics = dict(details['a']['metrics'])
    assert metrics['同口径同行数'] == '1' and metrics['同行市盈率中位数'] == '2.00倍'
    assert dict(details['e']['metrics'])['市盈率（同日决策估值）'] == '未核'
    assert details['e']['title'] == '财报资料未核'
    assert dict(details['f']['metrics'])['同行市盈率中位数'] == '1.50倍'
    events = section(details['a'], '事件进度与股东回报')['rows']
    assert len(events) == 1 and events[0][2] == '标题涉及提议'
    assert '已查公告' in section(details['b'], '事件进度与股东回报')['note']
    assert '清单未核' in section(details['f'], '事件进度与股东回报')['note']
    desk['day'] = '2026-11-01'
    assert dict(lens_fundamentals.build({}, desk)['byCode']['a']['metrics'])['同口径同行数'] == '0'


def test_turnover_and_debt_use_complete_matched_inputs():
    annual = dict(type='财报', period='2025-12-31', published='2026-03-15', version=1,
                  data=dict(profit=10, receivable=8, stock=12))
    quarter = dict(annual, period='2026-03-31', published='2026-04-15',
                   data=dict(profit=4, core=3, shares=10, revenue=40, cost=18, receivable=12, stock=6,
                             net=5, ocf=4, capex=0, cash=8, short=2, due=2), prior=dict(profit=2))
    desk = dict(day='2026-04-16', stocks={'a': dict(close=24)}, company=dict(companies={
        'a': dict(kind='一般企业', unit='元', records=[annual, quarter])}))
    item = lens_fundamentals.build({}, desk)['byCode']['a']
    rows = dict(section(item, '三表交叉核对')['rows'])
    assert rows['归母净利润同比'] == '100.00%'
    assert rows['经营净现金 / 合并净利润'] == '80.00%'
    assert rows['应收账款周转天数'] == '22.50天'
    assert rows['存货周转天数'] == '45.00天'
    assert rows['非受限货币资金 / 短借及一年内到期负债'] == '未核'
    assert section(item, '固定收盘价的敏感情景')['rows'][1] == ['+0%', '1.20元', '20.00倍']


def test_real_dividend_basis_and_company_specific_risks():
    firms = json.loads(assets.text('company.json'))
    desk = dict(day='2026-12-11', company=dict(companies=firms), stocks={c: dict(close=50) for c in firms})
    results = lens_fundamentals.build({}, desk)['byCode']
    for code, flat in [('sh600036', '20.16元'), ('sh600031', '4.90元'), ('sh600519', '519.81元')]:
        model = section(results[code], '股息折现敏感情景')
        assert model['rows'][1][2] == flat
        assert '2025 年' in model['note']
    bank = results['sh600036']
    assert section(bank, '股息折现敏感情景')['rows'][1] == ['10%', '16.46元', '20.16元', '25.70元']
    bank_risk = {k: v for k, v, _ in section(bank, '盈利质量与经营风险')['rows']}
    assert bank_risk['关注贷款率较年初'] == '0.16个百分点'
    assert bank_risk['信用成本'] == '0.72%'
    manufacturer = {k: v for k, v, _ in section(results['sh600031'], '盈利质量与经营风险')['rows']}
    assert manufacturer['归母与扣非利润差额'] == '12.80亿元'
    assert manufacturer['存货较年初'] == '20.07%'


def test_dividend_stage_payment_date_missing_amount_and_zero():
    row = dict(type='分红', period='2025-12-31', published='2026-05-01', version=1,
               stage='批准', final=0.8, interim=0)
    implementation = dict(row, published='2026-05-12', version=2, stage='实施公告', pay='2026-05-19')
    desk = dict(day='2026-05-10', stocks={'a': {}}, company=dict(companies={'a': dict(records=[row, implementation])}))
    for day in ('2026-05-10', '2026-05-18'):
        desk['day'] = day
        item = lens_fundamentals.build({}, desk)['byCode']['a']
        assert not any(t['title'] == '股息折现敏感情景' for t in item['tables'])
        assert any('缺已到派息安排日' in n for n in item['notes'])
    desk['day'] = '2026-05-19'
    item = lens_fundamentals.build({}, desk)['byCode']['a']
    assert section(item, '股息折现敏感情景')['rows'][1][2] == '8.00元'
    del implementation['interim']
    item = lens_fundamentals.build({}, desk)['byCode']['a']
    assert any('缺中期每股含税股息' in n for n in item['notes'])
    assert not any(t['title'] == '股息折现敏感情景' for t in item['tables'])


def test_current_rank_excludes_evening_revision_and_requires_price():
    report = dict(type='财报', period='2025-12-31', published='2026-03-01', version=1, data=dict(bvps=10))
    revision = dict(report, published='2026-03-06', time='16:01', version=2, data=dict(bvps=100))
    prices = {'2026-03-04': 9, '2026-03-05': 10}
    desk = dict(day='2026-03-06', stocks={'a': dict(close=10)}, company=dict(
        companies={'a': dict(kind='银行', records=[report, revision])}, prices={'a': prices}))
    item = lens_fundamentals.build({}, desk)['byCode']['a']
    assert section(item, '历年可见估值')['rows'][0][-1] == '100.00%'
    assert section(item, '固定收盘价的敏感情景')['rows'][1][1] == '100.00元'
    del desk['stocks']['a']['close']
    item = lens_fundamentals.build({}, desk)['byCode']['a']
    assert section(item, '历年可见估值')['rows'][0][-1] == '未核'
