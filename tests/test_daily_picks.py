from datetime import datetime
import json
from unittest.mock import Mock

import pandas as pd
import pytest

from ashare import ai_relay, automation, daily_picks as dp, paper, paths, pick_rank, web

DAY = '2026-12-16'


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name, value in dict(HOME=tmp_path, DATA=tmp_path/'data', DAILY=tmp_path/'daily', REPORTS=tmp_path/'复盘',
                            TRACK=tmp_path/'track.csv', SITE_KEY=tmp_path/'site_key.json', PUSH_ENABLED=False).items():
        monkeypatch.setattr(paths, name, value)
    paths.DATA.mkdir()
    clock = Mock(return_value=datetime.fromisoformat(DAY+'T16:05:00+08:00'))
    monkeypatch.setattr(paper, '_now', clock)
    monkeypatch.setattr(automation, '_ready', lambda day: True)
    folder = paths.day_dir(DAY)
    paper._write(folder/'summary.json', dict(day=DAY, mood='一般', up=10, down=20))
    paper._write(folder/'picks.csv', 'list,code,name,industry,pct,close,net_main\n'
                 'ladder,sh600001,甲股,银行,10,5.5,200000000\n'
                 'breakout,sh600001,甲股,银行,10,5.5,200000000\n'
                 'first,sz000002,乙股,地产,10,8,\n'
                 'first,sh600003,ST丙,地产,5,3,1\n'
                 'first,sz300001,丁股,软件,5,3,1\n')
    monkeypatch.setattr(dp.ai_relay, 'settings', lambda: dict(model='test-model'))
    (tmp_path/'relay_enabled').touch()
    (tmp_path/'relay.json').touch()
    monkeypatch.setattr(dp.ai_relay, 'PROFILE', tmp_path/'relay.json')
    monkeypatch.setattr(dp.ai_relay, '_key_file', lambda config: tmp_path/'relay.json')
    scores = {'sh600001': .02, 'sz000002': .004}
    monkeypatch.setattr(dp.bars, 'load', lambda: None)
    monkeypatch.setattr(dp.daily, 'load_info', lambda: pd.DataFrame(columns=['code', 'name', 'industry']))
    monkeypatch.setattr(dp.pick_rank, 'score', lambda day, bars, special: scores)
    ask = Mock(return_value=reply())
    monkeypatch.setattr(dp.ai_relay, '_ask', ask)
    return Mock(ask=ask, clock=clock, scores=scores)


def item(code='sh600001', **more):
    return dict(dict(code=code, reason='连板最高', counter='炸板多', giveup='低开放弃'), **more)


def reply(*picks, **more):
    return dict(dict(date=DAY, market='分化', picks=list(picks or [item()])), **more)


def ledger(*rows):
    frame = pd.DataFrame(rows, columns=['date', 'list', 'code', 'buy', 'gap', 'day1', 'd2', 'd3', 'rule'])
    frame['exit'] = ['没有该日行情' if pd.isna(b) and code == 'sz000002' else '收盘卖' for b, code in zip(frame.buy, frame.code)]
    frame.to_csv(paths.TRACK, index=False, encoding='utf-8-sig')


def test_packet_merges_lists_and_keeps_missing(home):
    data = dp.packet(DAY)
    rows = [dict(zip(data['columns'], r)) for r in data['candidates']]
    assert [(r['code'], r['lists']) for r in rows] == [('sh600001', ['连板', '突破']), ('sz000002', ['首板'])]
    assert rows[1]['net_main'] is None and rows[0]['net_main'] == 200000000
    assert data['market']['mood'] == '一般' and data['market']['zt'] is None


def test_first_record_is_final(home):
    assert dp.pick(DAY) == '已封存 1 只'
    before = dp._file(DAY).read_bytes()
    call = paper._read(dp._file(DAY))['call']
    assert call['model']=='test-model' and call['ms']>=0 and call['cost'] is None
    home.scores['sz000002'] = .05
    assert dp.pick(DAY) == '已有当日精选'
    assert dp._file(DAY).read_bytes() == before and home.ask.call_count == 1


@pytest.mark.parametrize('stamp', ['2026-12-16T14:59:00+08:00', '2026-12-16T21:38:00+08:00',
                                   '2026-12-17T16:05:00+08:00'])
def test_only_picks_before_the_outcome(home, stamp):
    home.clock.return_value = datetime.fromisoformat(stamp)
    with pytest.raises(ValueError, match='只在交易日'):
        dp.pick(DAY)
    home.ask.assert_not_called()


def test_late_reply_is_dropped(home):
    def slow(*args, **kwargs):
        home.clock.return_value = datetime.fromisoformat(DAY+'T21:40:00+08:00')
        return reply()
    home.ask.side_effect = slow
    with pytest.raises(ValueError, match='已过封存时间'):
        dp.pick(DAY)
    assert not dp._file(DAY).exists()


def test_rule_decides_order_line_and_count(home):
    for scores, want in [({'sh600001': .011, 'sz000002': .03}, ['sz000002', 'sh600001']),
                         ({'sh600001': .01, 'sz000002': .0101}, ['sz000002']), ({'sh600003': .5}, []), ({}, [])]:
        home.scores.clear()
        home.scores.update(scores)
        data = dp.packet(DAY)
        dp.choose(data)
        assert data['chosen'] == want
    assert data['candidates'][0][-1] is None


@pytest.mark.parametrize('answer', [
    reply(date='2026-12-15'), reply(market=''), reply(item('sz000002')), reply(item(), item('sz000002')),
    reply(item(counter='')), dict(reply(), picks=[]), dict(reply(), picks=['sh600001']), [], None])
def test_bad_replies_keep_the_rule_picks(home, answer):
    home.ask.return_value = answer
    assert '说明没拿到' in dp.pick(DAY)
    record = dp.load()[0][0]
    assert record['answer'] == dict(market='', picks=[dict(code='sh600001')]) and record['ai_error']
    assert '没拿到 AI 说明' in html()


def test_no_bars_means_no_record(home, monkeypatch):
    monkeypatch.setattr(dp.pick_rank, 'score', Mock(side_effect=ValueError('日线不全')))
    with pytest.raises(ValueError, match='日线不全'):
        dp.pick(DAY)
    assert not dp._file(DAY).exists()


def html():
    dp.write()
    return (paths.REPORTS/'每日精选.html').read_text(encoding='utf8')


def test_empty_night_is_recorded(home):
    home.scores['sh600001'] = .003
    home.ask.return_value = dict(reply(), picks=[])
    assert dp.pick(DAY) == '已封存，今晚空仓'
    text = html()
    assert '当晚没有股票入选' in text and '今晚空仓' not in text
    assert '分数最高的只有 +0.40%' in text and '另有空仓 1 晚' in text


def test_settlement_against_same_night_pool(home):
    home.scores['sz000002'] = .015
    home.ask.return_value = reply(item(), item('sz000002'))
    dp.pick(DAY)
    record = dp.load()[0][0]
    ledger([DAY, 'ladder', 'sh600001', 1, .02, .03, .04, None, None],
           [DAY, 'breakout', 'sh600001', 1, .02, .03, .04, None, None],
           [DAY, 'first', 'sz000002', 1, .03, -.01, -.06, None, None])
    night = dp.settle(record, dp.track.load_picks(paths.TRACK))
    assert [r['state'] for r in night['rows']] == ['已结算', '已结算']
    assert night['done'] and night['mine'] == pytest.approx(-.01) and night['pool'] == pytest.approx(-.01)
    text = html()
    assert '+4.00%' in text and '-6.00%' in text and '满 20 晚才给' in text


@pytest.mark.parametrize('row,state,done', [
    ([0, .1, None, None], '开盘涨停，买不进', True), ([0, None, None, None], '停牌', False),
    ([1, .02, .01, None], '待结算', False), ([None, None, None, None], '待结算', False)])
def test_unfilled_and_pending(home, row, state, done):
    dp.pick(DAY)
    ledger([DAY, 'ladder', 'sh600001', *row, None, None], [DAY, 'first', 'sz000002', 1, 0, 0, .01, None, None])
    night = dp.settle(dp.load()[0][0], dp.track.load_picks(paths.TRACK))
    assert night['rows'][0]['state'] == state and night['done'] is done


def test_candidate_without_quotes_does_not_block_the_night(home):
    dp.pick(DAY)
    ledger([DAY, 'ladder', 'sh600001', 1, .02, .03, .04, None, None],
           [DAY, 'first', 'sz000002', None, None, None, None, None, None])
    night = dp.settle(dp.load()[0][0], dp.track.load_picks(paths.TRACK))
    assert night['done'] and night['pool'] == pytest.approx(.04)


def test_changed_record_is_excluded(home):
    dp.pick(DAY)
    record = json.loads(dp._file(DAY).read_text(encoding='utf8'))
    record['answer']['picks'][0]['code'] = 'sz000002'
    dp._file(DAY).write_text(json.dumps(record), encoding='utf8')
    assert dp.load() == ([], [DAY]) and '原件核对不符' in html()


def test_schedule_needs_switch_and_still_writes_page_on_failure(home, monkeypatch, tmp_path):
    assert dp.scheduled(DAY) == '未启用'
    (tmp_path/'ai_picks_enabled').touch()
    page, good = paths.REPORTS/'每日精选.html', dp.pick_rank.score
    monkeypatch.setattr(dp.pick_rank, 'score', Mock(side_effect=ValueError('日线不全')))
    with pytest.raises(ValueError):
        dp.scheduled(DAY)
    assert '还没有精选' in page.read_text(encoding='utf8')
    monkeypatch.setattr(dp.pick_rank, 'score', good)
    home.ask.return_value = reply(item(reason='<script>x</script>'))
    assert dp.scheduled(DAY) == '已封存 1 只'
    text = page.read_text(encoding='utf8')
    assert '甲股 <small>600001' in text and '<script>x' not in text and '没有证据表明' in text


@pytest.mark.parametrize('clock,stops', [('16:20', False), ('19:10', True)])
def test_failure_does_not_block_close_note(home, monkeypatch, clock, stops):
    monkeypatch.setattr(automation, '_note', Mock())
    monkeypatch.setattr(ai_relay, 'scheduled_close', Mock(return_value='完成'))
    monkeypatch.setattr(dp, 'scheduled', Mock(side_effect=ValueError('日线不全')))
    log = Mock()
    monkeypatch.setattr(automation.daily, 'log', log)
    now = datetime.fromisoformat(f'{DAY}T{clock}:00')
    if stops:
        with pytest.raises(ValueError, match='每日精选未生成：日线不全'):
            automation.run('close', now)
    else:
        automation.run('close', now)
        assert 'close 完成' in log.call_args.args[0]
    automation._note.assert_called_once()
    assert any('每日精选未生成' in c.args[0] for c in log.call_args_list)


def test_relay_off_still_picks(home, tmp_path):
    (tmp_path/'relay_enabled').unlink()
    assert dp.pick(DAY) == '已封存 1 只'
    home.ask.assert_not_called()


def test_score_uses_only_the_day_and_before():
    days = [str(d.date()) for d in pd.bdate_range('2026-01-05', periods=70)]
    rows = []
    for n in range(4):
        last = 10.
        for i, day in enumerate(days):
            close = round(last*(1.1 if i == 65 and n < 2 else 1+.004*((i+n) % 3-1)), 2)
            rows.append(dict(date=day, code=f'sh60000{n}', open=last, high=max(last, close), low=min(last, close), close=close,
                             preclose=last, volume=1e6*(1+n+i % 4), amount=1e7*(1+n), adj=1.))
            last = close
    frame = pd.DataFrame(rows)
    got = pick_rank.score(days[65], frame)
    assert set(got) == {'sh600000', 'sh600001'}
    assert got == pick_rank.score(days[65], frame[frame.date <= days[65]])
    assert set(pick_rank.score(days[65], frame, {'sh600000'})) == {'sh600001'}
    with pytest.raises(ValueError, match='日线不全'):
        pick_rank.score('2026-12-31', frame)
    fit = pick_rank.model()
    assert (fit['threshold'], fit['top'], fit['exit']) == (.01, 2, 'd2')


def test_page_is_shared_online_and_repacks_only_on_change(home, monkeypatch):
    assert 'href="#v=每日精选"' in web.nav('复盘', online=True) and '每日精选' in dp.daily.online.CHANNELS
    pending = paths.DATA/'online_repack.pending'
    html()
    assert not pending.exists() and '每日精选' in dp.daily._pages()
    paths.SITE_KEY.write_text('{}')
    monkeypatch.setattr(paths, 'PUSH_ENABLED', True)
    html()
    assert not pending.exists()
    dp.pick(DAY)
    html()
    assert pending.exists()


def test_sealed_picks_are_pushed_in_the_same_run(home, monkeypatch):
    monkeypatch.setattr(automation, '_note', Mock())
    monkeypatch.setattr(ai_relay, 'scheduled_close', Mock(return_value='完成'))
    pending = paths.DATA/'online_repack.pending'
    monkeypatch.setattr(dp, 'scheduled', lambda day: pending.touch())
    retry = Mock(side_effect=lambda log: pending.unlink())
    monkeypatch.setattr(automation.online, 'retry_pending', retry)
    automation.run('close', datetime.fromisoformat(f'{DAY}T19:10:00'))
    retry.assert_called_once()
