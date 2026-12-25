from datetime import datetime
import json

from ashare import fund_repair as repair, paths


def test_late_fund_only_updates_missing_nav(tmp_path, monkeypatch):
    day = '2026-12-23'
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return cls(2026, 12, 23, 22, 40, tzinfo=tz)

    monkeypatch.setattr(repair, 'datetime', Clock)
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(repair.daily, 'log', lambda msg: None)
    monkeypatch.setattr(repair.feed.allocation, 'build', lambda d: {'funds':[{'code':'sh510300'}]})
    path = tmp_path/'decision'/f'{day}.json'
    path.parent.mkdir()
    initial = dict(day=day, updated=day+'T20:47', reports={}, news={}, quotes={},
                   failures=['sh510300 净值待公布或未取到', '其他待核'],
                   funds={'sh510300':{day:[4.003, None, 5928.25, '腾讯', None]}})
    path.write_text(json.dumps(initial))
    calls = []
    def source(url, *args, **kwargs):
        calls.append(url)
        return {'result':{'data':{'data':[dict(fbrq=day, jjjz='4.0072')]}}}
    monkeypatch.setattr(repair.feed.net, 'get_json', source)
    assert repair.fill_nav(day)
    assert not repair.fill_nav(day)
    assert len(calls) == 1 and 'getNav' in calls[0]
    result = json.loads(path.read_bytes())
    assert result['updated'] == initial['updated']
    assert result['navUpdated']['sh510300'] == day+'T22:40:00+08:00'
    assert result['failures'] == ['其他待核']
    assert result['funds']['sh510300'][day] == [4.003,4.0072,5928.25,'腾讯','新浪']
    path.write_text(json.dumps(initial))
    sealed = tmp_path/'scout'/day/'v1'/'scan.json'
    sealed.parent.mkdir(parents=True)
    sealed.touch()
    assert not repair.fill_nav(day)
    assert json.loads(path.read_bytes()) == initial and len(calls) == 1
