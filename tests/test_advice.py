"""复盘页「分析所选」：advice.py 算的数、页面上的面板、advice.js 的判断。"""
import json
import re
import shutil
import subprocess
from datetime import datetime

import pandas as pd
import pytest

from ashare import advice, patterns, recap, track, web
from helpers import make_bars, trading_days

DAYS = trading_days(40)
DAY = DAYS[-1]
NODE = shutil.which('node')


def _inputs():
    a = make_bars('sz000001', [10.] * 39 + [11.], days=DAYS)                     # 今天收盘涨停
    # 冲高回落、放量、破前低、破 5 日线；复权因子是 2，均线和前低要折回当天的价
    b = make_bars('sz000002', [10.] * 39 + [9.6], opens=[10.] * 40, highs=[10.] * 39 + [10.5],
                  lows=[10.] * 39 + [9.5], volumes=[1000.] * 39 + [3000.], days=DAYS, adj=2.)
    c = make_bars('sh600003', [8.] * 39, days=DAYS[:-1])                         # 今天没有行情
    lists = {'first': pd.DataFrame([dict(code='sz000001', name='甲', industry='电力', net_am=1e8, net_pm=2e8)]),
             'pullback': pd.DataFrame([dict(code='sz000002', name='乙', industry='银行')]),
             'ladder': pd.DataFrame(columns=['code', 'name', 'industry', 'boards']), 'breakout': None}
    picks = pd.DataFrame([dict(date=DAYS[-2], list='first', code='sh600003', name='丙'),
                          dict(date=DAYS[-2], list='ladder', code='sz000002', name='乙', boards=2),
                          dict(date=DAYS[-3], list='breakout', code='sz000004', name='丁'),
                          dict(date=DAYS[-4], list='first', code='sz000004', name='丁'),
                          dict(date=DAYS[-5], list='first', code='sz000005', name='戊'),   # 第 4 个交易日前的不带
                          dict(date=DAYS[-2], list='top', code='sz000006', name='己'),    # 不是四张名单之一
                          dict(date=DAY, list='first', code='sz000001', name='甲')]).reindex(columns=track.PICK_COLS)
    return pd.concat([a, b, c], ignore_index=True), lists, picks


def test_build_signals_prices_and_previous_lists():
    b, lists, picks = _inputs()
    f = patterns.signals(patterns.features(b))
    adv = advice.build(DAY, f, lists, picks, DAYS, b, None, {'sz000001': 3e8, 'sz000002': -5e7}, '东财')
    s = adv['stocks']
    assert (adv['day'], adv['flow'], sorted(s)) == (DAY, '东财', ['sh600003', 'sz000001', 'sz000002', 'sz000004'])
    assert s['sz000001'] == dict(n='甲', i='电力', t=['first'], am=1.0, pm=2.0, c=11.0, l=10.0, pct=10.0, vx=1.0,
                                 pl=10.0, m5=10.2, m10=10.1, m5n=10.25, dp=10.67, lu=12.1, zt=1, nm=3.0,
                                 tr=['多头', 10.0, 0.0])
    assert s['sz000002'] == dict(n='乙', i='银行', t=['pullback'], p=[[DAYS[-2][5:], 'ladder', 2]], c=9.6, l=9.5,
                                 pct=-4.0, vx=3.0, pl=10.0, m5=9.92, m10=9.96, m5n=9.9, dp=9.31, lu=10.56,
                                 s=['shadow', 'stall', 'prevlow', 'below5', 'below10'], sh=5.0, nm=-0.5,
                                 tr=['空头', -4.0, -8.6])
    stale = s['sh600003']                    # 停牌的写行情日期；主力净额没取到就不写，不当成 0
    assert (stale['n'], stale['d'], stale['c'], stale['p']) == ('丙', DAYS[-2], 8.0, [[DAYS[-2][5:], 'first']])
    assert not {'nm', 't', 's', 'zt'} & set(stale)
    assert s['sz000004'] == dict(n='丁', i='', p=[[DAYS[-3][5:], 'breakout'], [DAYS[-4][5:], 'first']])


def test_page_has_panel_only_with_data_and_checkup_note():
    b = make_bars('sz000001', [10.] * 39 + [11.])
    r = recap.build(b.date.iloc[-1], patterns.signals(patterns.features(b)), {})
    args = (r['summary'], [r['summary']], r['lists'], None, datetime(2026, 3, 2, 18))
    plain = web.page(*args)
    assert 'data-f="advice"' not in plain and 'id="adv"' not in plain and web.ADVICE_SCRIPT not in plain
    day = r['summary']['day']
    data = {'day': day, 'flow': '新浪', 'stocks': {'sz000001': {'n': '甲</script>', 'c': 11.0}}}
    h = pd.DataFrame({'list': ['top', 'first', 'pullback', 'all'], 'n': [9] * 4, 'done': [9] * 4,
                      'rule': [0.8, -0.54, -0.13, -0.13], 'win': [40] * 4})
    notes = {None: '体检还没算，说不了这几种买点以前赚不赚钱。', 'top': '明显好过随便买一只的只有最高板。',
             'none': '体检里四种买点次日开盘买、按规则卖，都没有明显好过随便买一只。'}
    for key, hist in {None: None, 'top': h, 'none': h[h['list'] != 'top']}.items():
        page = web.page(*args, history=hist, advice=data)
        box = page[page.index('<dialog id="adv"'):]
        box = box[:box.index('</dialog>')]
        assert notes[key] in box and f'数据截至 {day[5:]} 收盘，资金是新浪口径（和东财不同）。' in box
        assert json.loads(re.search(r'id="advice">(.*?)</script>', page)[1]) == data
        assert 'data-f="advice"' in page and web.ADVICE_SCRIPT in page


ADVICE_HARNESS = r'''const vm = require('node:vm');
const {src, data, hold, check} = JSON.parse(require('node:fs').readFileSync(process.argv[2], 'utf8'));
const store = {'ashare-holdings': hold};
const ctx = {
  document: {getElementById: id => id === 'advice' ? {textContent: data} : null,
             addEventListener: () => {}, querySelectorAll: () => []},
  localStorage: {getItem: k => k in store ? store[k] : null, setItem: (k, v) => { store[k] = v; }},
};
console.log(vm.runInNewContext(src + '\n;JSON.stringify((' + check + ')())', ctx));
'''

ADVICE_CHECK = r'''() => {
  const say = r => r.v + (r.why ? '：' + r.why : '');
  const S = ADV.stocks, out = {holdings: ADV_HOLD, verdicts: {}};
  for (const x of Object.values(S)) out.verdicts['买 ' + x.n] = say(advBuy(x));
  const hold = (k, x, h) => { out.verdicts['持 ' + k] = say(advHold(x, h)); };
  hold('流出', S.sh600002, {cost: 10});
  hold('碰到止损价', {c: 9.8, l: 9.3, pct: -2}, {cost: 10});
  hold('差一分', {c: 9.8, l: 9.31, pct: -2}, {cost: 10});
  hold('收盘破止损', {c: 9.2, l: 9, pct: -8}, {cost: 10});
  hold('涨停', S.sh600001, {cost: 10});
  hold('涨停但盘中碰到止损', S.sh600001, {cost: 11});
  hold('没填成本', S.sz000006, {cost: null});
  hold('没填成本有信号', S.sz000007, {cost: null});
  out.find = ['600396', 'SZ000530', 'sh000530', '300750', '688981', '602000', '回调', '没有这个名字'].map(advFind);
  out.body = {held: advBody('sz000004'), dip: advBody('sz000005'), gone: advBody('sz000009'), nobar: advBody('sz000008')};
  ADV.flow = '';
  out.verdicts['买 没主力，这天没资金'] = say(advBuy(S.sh600003));
  localStorage.setItem(ADV_KEY, '{坏了');
  out.corrupt = [advLoad(), ADV_ST.stored];
  return out;
}'''

STOCKS = {
    'sh600001': dict(n='涨停', t=['first'], c=11.0, l=10.2, pct=10.0, zt=1, s=['below5'], nm=1.2),
    'sh600002': dict(n='流出', t=['breakout'], c=10.5, l=10.0, pct=5.0, nm=-0.3),
    'sh600003': dict(n='没主力', t=['first'], c=11.0, l=10.0, pct=10.0, zt=1),
    'sz000004': dict(n='回调', t=['pullback', 'first'], p=[['12-10', 'ladder', 2]], c=9.5, l=9.4, pct=-3.0, m5n=9.7,
                     s=['prevlow', 'below5', 'below10'], nm=-0.8),
    'sz000005': dict(n='回调上影', t=['pullback'], c=10.0, l=9.7, pct=-3.0, lu=10.45, dp=9.6, s=['shadow'], sh=4.0,
                     nm=0.5),
    'sz000006': dict(n='昨天的', p=[['12-10', 'first']], c=9.0, l=8.8, pct=-1.0),
    'sz000007': dict(n='放量', t=['breakout'], c=10.1, l=9.9, pct=1.0, s=['stall'], vx=2.5, nm=0.2),
    'sz000008': dict(n='没行情', p=[['12-09', 'first']]),
    'sz000010': dict(n='平平', t=['breakout'], c=10.5, l=10.2, pct=3.0, nm=0.0),
}


@pytest.mark.skipif(not NODE, reason='没装 node，跳过「分析所选」的判断')
def test_panel_verdicts_follow_user_rules(tmp_path):
    """12-04 用户说的买卖规则逐条核对；回调放宽、收盘涨停、止损先看、资金没数不当成没流出。"""
    hold = {'sz000004': {'cost': 10, 'size': 3}, 'sh600002': {'cost': '10.5', 'size': 11},
            'sh600003': {'cost': -1, 'size': 2.5}, 'bad': {'cost': 1}, 'sz000001': None}
    data = {'day': '2026-12-11', 'flow': '东财', 'stocks': STOCKS}
    (tmp_path / 'in.json').write_text(json.dumps({
        'src': web.CARD_SCRIPT + web.ADVICE_SCRIPT, 'data': json.dumps(data, ensure_ascii=False),
        'hold': json.dumps(hold), 'check': ADVICE_CHECK}, ensure_ascii=False), encoding='utf-8')
    (tmp_path / 'run.cjs').write_text(ADVICE_HARNESS, encoding='utf-8')
    result = subprocess.run([NODE, 'run.cjs', 'in.json'], cwd=tmp_path, capture_output=True, encoding='utf-8',
                            errors='replace')
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out['holdings'] == {'sz000004': {'cost': 10, 'size': 3}, 'sh600002': {'cost': 10.5, 'size': None},
                               'sh600003': {'cost': None, 'size': None}}
    assert out['verdicts'] == {
        '买 涨停': '可以考虑建仓：收盘涨停，主力净流入',
        '买 流出': '先等等：出现主力净流出',
        '买 没主力': '可以考虑建仓：收盘涨停；主力净额没取到，没核对',
        '买 回调': '可以考虑建仓：回调没出现长上影、放量滞涨（主力净流出、破 5 日线回调不算）',
        '买 回调上影': '先等等：出现长上影',
        '买 昨天的': '不在你今天的四种买点里：前几天在名单里，今天没进',
        '买 放量': '先等等：出现放量滞涨',
        '买 没行情': '不在你今天的四种买点里：前几天在名单里，今天没进',
        '买 平平': '可以考虑建仓：没出现长上影、放量滞涨、破 5 日线',
        '持 流出': '考虑减仓：出现主力净流出',
        '持 碰到止损价': '到止损了：盘中最低 9.30，碰到了成本 -7%（9.30）',
        '持 差一分': '可以继续拿：没出现你的卖出信号；主力净额没取到，没核对',
        '持 收盘破止损': '到止损了：收盘比成本 -8.0%',
        '持 涨停': '可以继续拿：收盘涨停',
        '持 涨停但盘中碰到止损': '到止损了：盘中最低 10.20，碰到了成本 -7%（10.23）',
        '持 没填成本': '可以继续拿：没出现你的卖出信号；主力净额没取到，没核对；没填成本，止损没核对',
        '持 没填成本有信号': '考虑减仓：出现放量滞涨；没填成本，止损没核对',
        '买 没主力，这天没资金': '可以考虑建仓：收盘涨停；这天没有资金数据，主力没核对'}
    assert out['find'] == ['sh600396', 'sz000530', None, None, None, None, 'sz000004', None]
    held, dip = out['body']['held'], out['body']['dip']
    for text in ('<p class="adv-v adv-warn"><b>考虑减仓</b>：出现破前低、破 5 日线、主力净流出</p>',
                 '10.00 → 9.50，<span class="down">-5.0%</span> · 3 成仓',
                 '-7% 9.30 · -10% 9.00；3 成仓碰到时约亏账户 2.1% / 3.0%', '今天 回调、首板；前几天 12-10 2 板',
                 '主力 <span class="down">-0.80 亿</span>', '明天看这几个价（你说过的卖点）',
                 '跌破今天最低 9.40（破前低）', '收盘低于 9.70（破 5 日线）', '碰到 9.30（成本 -7%）'):
        assert text in held
    for text in ('<b>先等等</b>：出现长上影', '<span class="pill">长上影 4.0%</span>', '明天要买的话',
                 '开盘就涨停（10.45）买不进', '回落 3% 挂 9.60：比今天最低 9.70 还低，挂到这里成交时已经破前低',
                 '按今天收盘算，-7% 是 9.30、-10% 是 9.00', '跌破 9.70（今天最低，比收盘低 3.0%）就是破前低'):
        assert text in dip
    assert all('没有这只票的数' in out['body'][k] for k in ('gone', 'nobar'))
    assert out['corrupt'] == [{}, False]
