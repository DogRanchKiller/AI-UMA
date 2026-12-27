import base64
import hashlib
import json
import re

import pytest

from ashare import daily, paths, web, online, web_hubs
from test_online import _open


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name, root in [('HOME',tmp_path),('DATA',tmp_path/'data'),('DAILY',tmp_path/'data/daily'),
                       ('NOTES',tmp_path/'notes.json'),('REPORTS',tmp_path/'复盘')]:
        monkeypatch.setattr(paths,name,root)
    for flag in ('core_only','research_pages'):
        (tmp_path/f'{flag}_enabled').touch()
    day = '2026-12-11'
    folder = paths.day_dir(day)
    daily._write_text(json.dumps(dict(day=day,zt=3,dt=None,down=0,up=8)),folder/'summary.json')
    daily._write_text('code,name,list,close,boards\nsh600000,甲,first,10,1\nsh600000,甲,breakout,10,1\n',folder/'picks.csv')
    for name in ('最新',day):
        daily._write_text(web._doc('复盘',web.nav('复盘')+'<main>收盘摘要</main>'),paths.REPORTS/f'{name}.html')
    for name in ('决策','模拟','每日精选','专项研究'):
        daily._write_text(f'<main data-date="2026-12-10">{name}独有内容</main>', paths.REPORTS/f'{name}.html')
    daily._write_text(json.dumps(dict(day=day,status='部分缺失',missing=['封存'],checks={'机密':'持仓样本888'})),
                      paths.DATA/'mainline'/day/'status.json')
    return tmp_path


def test_four_entries_keep_sources_separate(home):
    data, pages = daily._live_payload()
    daily._write_hubs(data,pages)
    assert data['entry']=='今天' and '决策' in pages and 'AI研究' not in pages
    for key in web.HUBS:
        html = (paths.REPORTS/f'{key}.html').read_text('utf-8')
        assert html == pages[key]
        nav = html.split('<div class="views">')[1].split('</div>')[0]
        assert re.findall('data-v="(.*?)"',nav)==['今天','持仓','机会','成绩']
        assert re.findall('>([^<]+)</a>',nav)==['今天','标记的股票','机会','成绩']
        assert not any(secret in html for secret in (str(home),'site_key.json','持仓样本888','模拟独有内容','每日精选独有内容'))
    for k in ('今天','复盘'):
        assert '每日精选' not in pages[k] and '模拟账户' not in pages[k]
    assert '总状态部分缺失' in pages['今天'] and '待核对：封存' in pages['今天']
    assert '<strong class="down">—</strong>' in pages['今天'] and '下跌 0 家' in pages['今天']
    assert pages['机会'].count('data-search="sh600000 甲"')==1 and '未经验证' in pages['机会']
    assert '首板、突破' in pages['机会']
    assert '数据 2026-12-10<span>2026-12-25 已停用</span>' in pages['归档']
    assert 'href="决策.html#journal"' in pages['成绩']
    for href in re.findall(r'href="([^"]+\.html)"',pages['归档']):
        assert (paths.REPORTS/href).is_file()


def test_today_separates_slots_from_valid_quotes_and_rejects_stale_checks(home):
    day = '2026-12-11'
    check = paths.DATA/'minute'/day/'check.json'
    (home/'offline_preview').touch()
    payload = dict(day=day, valid=1, expected=242, missing_slots=['09:31'])
    daily._write_text(json.dumps(payload),check)
    _, pages = daily._live_payload()
    assert '已采 241/242 档，重点股有效报价 1/242（0.41%），缺档 09:31' in pages['今天']
    assert '行情不会刷新' in pages['今天']
    daily._write_text(json.dumps(dict(payload,day='2026-12-10')),check)
    _, pages = daily._live_payload()
    assert '缺分钟核对结果' in pages['今天'] and '0.41%' not in pages['今天']


def test_pick_history_uses_as_of_record_and_labels_source(home,monkeypatch):
    from ashare import daily_picks
    records = [dict(packet=dict(date=day),answer=dict(picks=[],market='说明'))
               for day in ['2026-12-10','2026-12-14']]
    monkeypatch.setattr(daily_picks,'load',lambda:(records,[]))
    _, pages = daily._live_payload()
    assert '每日精选 · 2026-12-10 · 旧数据' in pages['机会']
    assert '规则选股和排序，AI 只写说明' in pages['机会']
    assert '2026-12-14' not in pages['机会']


def test_followup_and_study_do_not_turn_missing_evidence_into_zero(home):
    day = '2026-12-11'
    file = paths.DATA/'minute'/day/'quote-followup.json'
    summary = {k:dict(due=3,exact=2,has_ask=1) for k in ('5','10','15')}
    daily._write_text(json.dumps(dict(day=day,through='15:00',summary=summary)),file)
    daily._write_text('{',paths.DATA/'selection-study'/day/'ai'/'receipt.json')
    _, pages = daily._live_payload()
    assert '15 分钟 · 有效 2/3，有卖一价量 1' in pages['今天']
    assert '独立 AI · 原件无效' in pages['成绩'] and '协作 · 缺单' in pages['成绩']
    daily._write_text(json.dumps(dict(day=day,through='11:30',summary=summary)),file)
    assert '尚未核实' in web_hubs._followup(day)


def test_archive_dates_distinguish_cutoff_and_recovery(home):
    factor = '<script id="factor-data" type="application/json">{"through":"2026-12-11","archive":{"end":"2026-12-17"}}</script>'
    daily._write_text('历史复盘',paths.REPORTS/'2026-12-18-事后复盘.html')
    data = {'day':'','lists':[]}
    pages = {'因子':factor,'AI进化中心':'无日报'}
    archive = web_hubs.build(data,pages,[])['归档']
    assert '数据 2026-12-17' in archive and '数据 2026-12-11' not in archive
    assert '数据日期没取到' in archive and archive.count('2026-12-25 已停用') == 3
    assert '数据 2026-12-18</span></a>' in archive
    (home/'core_only_enabled').unlink()
    assert '已停用' not in web_hubs.build(data,pages,[])['归档']


def test_missing_reports_are_not_zero(home):
    pages = web_hubs.build({'day':'','lists':[]},{},[])
    assert '还没有收盘摘要' in pages['今天'] and '收盘分析没取到' in pages['持仓'] and '<h1>标记的股票</h1>' in pages['持仓']
    assert '成绩单没取到' in pages['成绩'] and '0.00%' not in pages['成绩']
    assert '候选没取到' in pages['机会']
    assert '收盘已更新' not in pages['今天']


def test_single_outdated_account_is_not_a_current_return(home):
    card = dict(through='2026-12-25', accounts={
        'A1':dict(equity=19875.81,curve={'2026-12-25':19875.81}),
        'D1':dict(equity=19642.39,curve={'2026-12-23':19642.39},cumulative=-.01788,filled=3)})
    daily._write_text(json.dumps(card),paths.DATA/'scorecard/scorecard.json')
    html = web_hubs._score('2026-12-25',{})
    table, note = html.split('<tbody>',1)[1].split('</tbody>',1)
    assert '19,875.81' in table and '待核' in table
    assert '19,642.39' not in table and '-1.79%' not in table and '3 笔' not in table
    assert 'D1：' in note and '2026-12-23' in note and '19,642.39' in note


def test_board_order_and_reasons(home):
    daily._write_text('code,name,list,close,boards,reason\nsh600000,甲,first,10,1,封板\n'
                      'sh600001,乙,first,11,1,首封\nsh600002,丙,breakout,12,0,突破平台\n'
                      'sh600000,甲,breakout,10,1,放量\n', paths.day_dir('2026-12-11')/'picks.csv')
    _, pages = daily._live_payload()
    boards = pages['机会'].split('id="boards"')[1].split('</section>')[0]
    names = re.findall(r'data-search="\w+ (.*?)"',boards)
    assert names == ['甲','乙','丙']
    assert '首板、突破' in boards and '首板：封板 · 突破：放量' in boards
    for key,title,expected in [('first','首板',['甲','乙']),('breakout','突破',['丙','甲'])]:
        ranks = re.search(fr'value="{key}" data-order="(.*?)">{title} · 2</option>',boards)
        assert [names[i] for i in json.loads(ranks[1])] == expected


def test_preview_only_with_marker(home):
    daily._write_text(json.dumps(dict(day='2026-12-11',status='失败',missing=['收盘原件','封存','内部细节'])),
                      paths.DATA/'mainline/2026-12-11/status.json')
    page = daily._live_payload()[1]['今天']
    assert '总状态失败' in page and '离线存档预览' not in page
    (home/'offline_preview').touch()
    page = daily._live_payload()[1]['今天']
    assert '离线存档预览' in page and '总状态失败' not in page and '内部细节' not in page
    assert '这是用 2026-12-11 存档离线生成的预览，副本缺收盘原件、封存，不代表线上运行状态' in page


def test_close_requires_marker_and_data(home):
    folder = paths.day_dir('2026-12-11')
    s = dict(day='2026-12-11',zt=3,dt=0,zb=1,zb_rate=.25,net_main=0,up=8,down=0,amount=100,
             indices=[dict(code='sh000001',pct=0),dict(code='sz399001',pct=1)])
    daily._write_text(json.dumps(s),folder/'summary.json')
    assert '收盘已更新' not in daily._live_payload()[1]['今天']
    daily._write_text('已发布',folder/'published.txt')
    assert '收盘已更新' in daily._live_payload()[1]['今天']
    daily._write_text(json.dumps(dict(s,dt=None)),folder/'summary.json')
    assert '收盘已更新' not in daily._live_payload()[1]['今天']


def test_phone_and_encrypted_destinations(home):
    local = ('明日','盘中跟踪','消息中心','自动运行')
    for name in local:
        daily._write_text('<main>本机</main>',paths.REPORTS/f'{name}.html')
    data, pages = daily._live_payload()
    key = b'1'*32
    packed = online.site_files(data,pages,key,'dGVzdA==',1000)
    available = {k+'.html' for k in web.HUBS} | {'最新.html','盘中.html'}
    for name in ('今天','机会','成绩'):
        phone = web.copy_page(pages[name],available)
        encrypted = _open(json.loads(packed[f'page-{name}.json']),key)['pages'][name]
        for dest in (*local,'决策'):
            href = f'href="{dest}.html{"#journal" if dest=="决策" else ""}"'
            assert href not in phone
            assert (href in encrypted) == (name=='成绩' and dest=='决策')
        assert 'href="今天.html"' in phone
    assert all(f'href="{k}.html"' in pages['今天']+pages['机会'] for k in local)


def test_encrypted_entries_without_retired_research(home):
    data, pages = daily._live_payload()
    salt = b'hub-test'
    key = hashlib.pbkdf2_hmac('sha256',b'offline-test-only',salt,1000)
    files = online.site_files(data,pages,key,base64.b64encode(salt).decode(),1000)
    index = _open(json.loads(files['pages-index.json']),key)
    assert index['home']['entry']=='今天' and set(index['tags'])==set(pages)
    assert '持仓样本888' not in files['index.html'] and '收盘摘要' not in files['index.html']
    for name in web.HUBS:
        box = json.loads(files[f'page-{name}.json'])
        expected = pages[name]
        if name == '归档':
            local = '<a class="line local" data-v="专项研究" href="专项研究.html">专项研究<span class="stamp">数据 2026-12-10<span>2026-12-25 已停用</span></span></a>'
            assert expected.count(local) == 1
            expected = expected.replace(local,'')
        assert index['tags'][name]==box['tag'] and _open(box,key)['pages'][name]==expected


def test_million_shows_summary_without_trades(home):
    file = paths.DATA/'ai_million/account.json'
    assert '没取到日结' in web_hubs._million('2026-12-11')
    close = dict(day='2026-12-11',equity=100532000,pnl=-126000,daily_return=-.00125,total_return=.00532,pending=[])
    book = dict(days=[close],pending=[],max_drawdown=.0182,incomplete=False,positions={'sh600036':dict(qty=700)},
                trades=[dict(message_id='内部编号',code='sh600036',action='买入',qty=700,reason='内部理由')])
    daily._write_text(json.dumps(book),file)
    _, pages = daily._live_payload()
    html = pages['成绩']
    assert all(x in html for x in ('AI 百万账户','1,005,320.00','-1,260.00','+0.53%','1.82%'))
    assert not any(x in html for x in ('600036','内部编号','内部理由','暂估'))
    assert all('百万' not in text for name,text in pages.items() if name!='成绩')
    book.update(pending=['sh600036'],incomplete=True,max_drawdown=None,days=[dict(close,equity=None,pnl=None,daily_return=None,total_return=None)])
    daily._write_text(json.dumps(book),file)
    html = web_hubs._million('2026-12-12')
    assert '待核' in html and '暂估' in html and '旧数据' in html and '600036' not in html
    assert '0.00' not in html
