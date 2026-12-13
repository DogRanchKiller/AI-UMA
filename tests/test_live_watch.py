import json
import re

from ashare import daily, live, minute, paths
from test_live_phone import _run, node
from test_minute import A, B, C, archive, at, quote
from test_minute_review import daily as save_bars
from test_sources import qq


def test_local_base_only_contains_traded_main_board_and_stays_local(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    monkeypatch.setattr(paths, 'REPORTS', tmp_path / 'report')
    market = paths.day_dir('2026-12-10') / 'market.csv'
    daily._write_text('code,name,low,close,volume,trade_date\n'
                      f'{A},甲,19,20,200,2026-12-10\n{B},ST乙,8,10,5,2026-12-10\n'
                      f'{C},丙,5,6,0,2026-12-10\n', market)
    data = {'day': '2026-12-10', 'lists': []}
    daily.write_local_live(data)
    local = (paths.REPORTS / '盘中.html').read_text(encoding='utf-8')
    payload = json.loads(local.split('id="page-data">')[1].split('</script>')[0])
    assert payload['watchBase'] == {A: [19, 20, '甲']}
    assert 'watchBase' not in data and 'ashare-watch-' not in live.page(online=True)


SETUP = r'''
const a='sh600001', b='sz000001', c='sz000002', urls=[];
S.data = {...DATA, day: '2026-12-10', lists: DATA.lists.slice(0, 1), watchBase:{[a]: [19,20,'甲']}};
localStorage.setItem(ADV_KEY, JSON.stringify({[c]: {cost: 7, size: 3}}));
localStorage.setItem(FOLLOW_KEY, JSON.stringify({watch: [b,c]}));
window.addEventListener = (k, cb) => window[k] = cb;
S.watch.start();
wantBase = () => {};
async function feed(hm, reply) {
  setClock('2026-12-11T' + hm + ':15');
  get = async url => {urls.push(url); if (!reply) throw Error('断批'); return reply;};
  await run('quotes');
}
'''


@node
def test_watch_and_close_agree_on_seven_kinds_and_first_per_day(tmp_path, archive, qq):
    save_bars([('2026-12-10', A, 20, 19, 1)])
    frames = []
    for i, price in enumerate([10, 11, 10.95, 11, 10.8, 11, 9.5, 9.49]):
        hm = f'10:0{i}'
        frames.append([hm, quote(A, hm, price=price, preclose=10, up=11, ask=0, ask_vol=0,
                                 vol=100 * (i + 1) + (300 if i >= 6 else 0),
                                 amount=100000 * (i + 1) + (5e6 if i >= 6 else 0))])
    for i, price in enumerate([10, 10, 10, 10, 10, 10.2, 10.3, 9.8]):
        hm = f'14:3{i}'
        frames.append([hm, quote(A, hm, price=price, preclose=10, up=11, vol=2000+i, amount=1e7+i)])
    for hm, text in frames:
        qq[0].append((200, text))
        minute.capture(clock=lambda: at(hm))
    events = minute.check()['events']
    assert len(events) == 7
    result = _run(tmp_path, SETUP + 'const frames = ' + json.dumps(frames) + r''';
      for (const f of frames) await feed(...f);
      $('watch-more').click();
      const html = $('watch-events').innerHTML;
      setClock('2026-12-14T09:31:00'); S.watch.render();
      return {html, next: $('watch-events').innerHTML};''')
    rows = re.findall(r'<time>([^<]+)</time>.*?<strong[^>]*>([^<]+)</strong><b>([^<]+)</b>', result['html'])
    assert sorted(rows) == sorted((e['minute'], e['kind'], f"{e['price']:.2f}") for e in events)
    assert '折算昨低 9.5000' in result['html'] and '4.00 倍' in result['html'] and not result['next']


@node
def test_watch_prioritizes_held_without_changing_the_four_lists(tmp_path):
    frames = [[hm, ''.join(quote(code, hm, price=price, name=name, preclose=10, up=11, ask=0, ask_vol=0)
                           for code, name in [(A, '甲'), (B, '乙'), (C, '丙')])]
              for hm, price in [('10:00', 10), ('10:01', 11)]]
    result = _run(tmp_path, SETUP + 'const frames = ' + json.dumps(frames) + r''';
      for (const f of frames) await feed(...f);
      const html = $('watch-events').innerHTML;
      localStorage.setItem(FOLLOW_KEY, JSON.stringify({watch:[c]})); window.storage({key:FOLLOW_KEY});
      const reduced = $('watch-state').textContent;
      localStorage.setItem(ADV_KEY, '{'); window.storage({key:ADV_KEY});
      return {html, urls, reduced, coverage:cover(null), list:listLines()[0], blocked:$('watch-clear').hidden && $('watch-send').disabled};''')
    assert result['html'].index('持仓') < result['html'].index('关注') < result['html'].index('四榜')
    assert len(result['urls']) == 2 and all(u.endswith('q=sh600001,sz000002,sz000001,sh000001,sz399001,sz399006')
                                           for u in result['urls'])
    assert result['coverage'] == {'n': 1, 'got': 1} and result['list'].startswith('1 只（首板 1）：')
    assert '连续报价 2/2 只' in result['reduced'] and result['blocked']


@node
def test_watch_breaks_on_gaps_unknown_ask_and_bad_quotes(tmp_path):
    def sealed(hm, **kw):
        return quote(A, hm, price=11, up=11, ask=0, ask_vol=0, **kw)

    frames = [['09:30', sealed('09:30')], ['09:31', None], ['09:32', quote(A, '09:32', up=11)],
              ['09:33', quote(A, '09:33', up=11, price=11, ask_vol=0)], ['09:34', sealed('09:34')],
              ['09:35', quote(A, '09:35', up=11, status='S')], ['09:36', sealed('09:36')],
              ['09:37', quote(A, '09:37', up=11)*2], ['09:38', sealed('09:38')],
              ['09:39', quote(A, '09:39', up=11, vol=99)], ['09:40', sealed('09:40')],
              ['09:41', quote(A, '09:41', up=11, stamp='20261211094120')], ['11:30', sealed('11:30')],
              ['13:00', quote(A, '13:00', up=11)], ['14:56', quote(A, '14:56', up=11)], ['14:57', sealed('14:57')]]
    result = _run(tmp_path, SETUP + 'const frames = ' + json.dumps(frames) + r''';
      const states = [];
      for (const f of frames) {await feed(...f); states.push($('watch-state').textContent);}
      return {states, html:$('watch-events').innerHTML};''')
    assert not result['html'] and '未取到' in result['states'][1] and '间断' in result['states'][2]
    assert '收盘集合竞价' in result['states'][-1]


@node
def test_watch_quality_per_stock_resets_comparison_at_lunch_and_after_gap(tmp_path):
    frames = []
    for hm in ('11:27', '11:28', '11:30', '13:00', '13:01', '13:02', '13:03'):
        text = quote(B, hm, up=11)
        if hm not in ('11:30', '13:00'):
            text += quote(C, hm, up=11 if hm != '13:02' else '')
        frames.append([hm, text])
    result = _run(tmp_path, SETUP + 'const frames = ' + json.dumps(frames) + r''';
      const states = [];
      for (const f of frames) {
        await feed(...f);
        states.push([$('watch-stocks').innerHTML.replace(/<[^>]+>/g,''), $('watch-state').textContent]);
      }
      setClock('2026-12-11T13:05:00'); S.watch.render();
      return {states, stale:$('watch-stocks').innerHTML};''')
    states = result['states']
    assert '可比项未触发 · 有效 2/2 档 最长缺 0 档 · 延迟 7 秒' in states[1][0]
    assert '数据不足 · 有效 2/4 档 最长缺 2 档' in states[2][0]
    assert '间断' not in states[3][1] and states[3][0].count('数据不足') == 2
    assert '数据不足 · 有效 3/6 档 最长缺 2 档' in states[4][0]
    assert '数据不足 · 有效 4/7 档' in states[5][0] and '可比项未触发 · 有效 6/7 档' in states[5][0]
    assert '未触发' not in result['stale'] and '延迟' not in result['stale']
