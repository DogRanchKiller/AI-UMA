import json
import re

from ashare import daily, paths, web_research, web_study


def test_local_study_date_and_privacy(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'REPORTS', tmp_path)
    days = ['2026-12-17', '2026-12-18']

    def sample(day, item=None):
        row = dict(title='原文</script>', detail=day, code='sh600000', name='浦发银行',
                   members=['sh600000'], config='PRIVATE', url='https://static.cninfo.com.cn/finalpage/2026-12-17/100.pdf')
        return dict(summary=day, rows=[row] if day == days[0] else [], gaps=[], sources=[], packet='PRIVATE')

    for _, module in web_study.TOPICS.values():
        monkeypatch.setattr(module, 'build', sample)
    def announcements(day):
        data = sample(day)
        data['documents'] = len(data['rows'])
        if data['rows']:
            data['rows'].append(dict(title='历史摘录', detail='旧资料', previous='PRIVATE'))
        return data

    monkeypatch.setattr(web_study.study_news, 'build', announcements)
    page = web_study.page(dict.fromkeys(days, {'config': 'PRIVATE'}))
    assert 'PRIVATE' not in page
    records = {day: json.loads(payload) for day, payload in re.findall(
        r'<script type="application/json" data-date="(.*?)" data-count="\d+">(.*?)</script>', page)}
    assert records[days[0]]['news']['rows'][0]['title'] == '原文</script>'
    assert [r['current'] for r in records[days[0]]['news']['rows']] == [True, False]
    assert set(records[days[0]]['trace']['rows'][0]) == {'title', 'code', 'detail'}
    assert records[days[0]]['customer']['rows'] == [dict(title='原文</script>', detail=days[0], code='sh600000')]
    assert records[days[0]]['flow']['rows'][0]['members'] == ['sh600000']
    assert all(not topic['rows'] for topic in records[days[1]].values())
    assert page.count('https://static.cninfo.com.cn/') == 1
    assert 'id="study-link" href=' not in web_research.page({})
    (tmp_path / '专项研究.html').write_text(page, encoding='utf-8')
    assert 'id="study-link" href="专项研究.html"' in web_research.page({})
    assert daily._pages() == {}
