"""收盘自动化流水线：只串流程，不训练、不改 output/ 产物。"""
import json
from pathlib import Path
from runpy import run_path

import pytest

A = run_path(str(Path(__file__).resolve().parents[1] / 'scripts/15_auto_daily.py'))

SNAPSHOT = {
    'date': '2026-11-23', 'score_date': '2026-11-20', 'score_age': 1,
    'ranked_count': 5192, 'screened_count': 259, 'gate': False,
    'matches': [{'code': 'sh601963', 'name': '重庆银行', 'rank': 7}], 'unknown': [],
}


class Proc:
    def __init__(self, stdout='', stderr='', returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


def fake(calls, mapping):
    """按脚本名返回预置结果，并记录实际调用顺序。"""
    def runner(cmd, cwd, timeout):
        joined = ' '.join(cmd)
        # 先匹配最具体的键（脚本名长于 --json 之类的开关）
        name = next((k for k in sorted(mapping, key=len, reverse=True) if k in joined), None)
        calls.append((name, joined))
        if name is None:
            return Proc(returncode=1, stderr='unexpected command')
        out = mapping[name]
        return out if isinstance(out, Proc) else Proc(**out)
    return runner


@pytest.fixture(autouse=True)
def target_clock(monkeypatch):
    from datetime import datetime
    monkeypatch.setitem(A['run_daily'].__globals__, 'now_shanghai',
                        lambda: datetime(2026, 11, 23, 16, tzinfo=A['SHANGHAI']))


def ok_record():
    return json.dumps({'target_date': SNAPSHOT['date'], 'market_date': SNAPSHOT['date'],
                       'score_date': SNAPSHOT['score_date'], 'gate': False, 'watch_status': 'strategy_closed',
                       'mode': 'record', 'result': 'written', 'snapshot': SNAPSHOT,
                       'changes': {}}, ensure_ascii=False)


def ok_review():
    return json.dumps([{'status': 'pending'}, {'status': 'complete'}], ensure_ascii=False)


def ok_paper(status='已按信号调仓'):
    return json.dumps({
        'as_of': SNAPSHOT['date'], 'mode': 'trade', 'signal_date': '2026-11-20', 'status': status, 'gate': False,
        'equity': 100000.0, 'cash': 10000.0, 'missing': [], 'notes': ['本期只买不卖'],
        'buys': [{'code': 'sh601963', 'name': '重庆银行', 'shares': 900, 'price': 10.97,
                  'amount': 9883.0, 'weight_pct': 10.0}],
        'sells': [],
    }, ensure_ascii=False)


def test_happy_path_records_and_reviews(tmp_path):
    calls = []
    run = A['run_daily'](
        mode='record', serve_url='', runs_dir=tmp_path / 'runs', auto_dir=tmp_path / 'auto',
        runner=fake(calls, {'01_fetch.py': Proc(stdout='实际行情已新 5192/5192'),
                            '--record': Proc(stdout='日志噪声\n' + ok_record()),
                            '--review': Proc(stdout=ok_review()),
                            '16_paper_trade.py': Proc(stdout=ok_paper())}))
    assert [name for name, _ in calls] == ['01_fetch.py', '--record', '--review', '16_paper_trade.py']
    assert run['status'] == 'ok' and A['exit_code'](run['status']) == 0
    assert run['snapshot']['score_date'] == '2026-11-20'
    assert '达标 1 只' in run['report'] and 'sh601963' in run['report']
    assert '未到期 1；已复核 1' in run['report']
    assert '## 今日操作单（模拟盘）' in run['report'] and '| sh601963 重庆银行 | 900 |' in run['report']
    assert '不是买入指令' not in run['report']  # 闸门关闭时不写反向文字
    run_dir = Path(run['run_dir'])
    assert (run_dir / 'report.md').is_file() and (run_dir / '01_fetch.log').is_file()
    assert json.loads((tmp_path / 'auto' / 'latest.json').read_text(encoding='utf-8'))['status'] == 'ok'
    history = (tmp_path / 'auto' / 'history.csv').read_text(encoding='utf-8').splitlines()
    assert history[0].startswith('date,started_at,mode,status,fetch,record,review')
    assert history[1].split(',')[3] == 'ok'


def test_holiday_is_skipped_not_failed(tmp_path):
    calls = []
    run = A['run_daily'](
        mode='record', serve_url='', runs_dir=tmp_path / 'runs', auto_dir=tmp_path / 'auto',
        runner=fake(calls, {'01_fetch.py': Proc(stdout='实际行情已新 0/5192'),
                            '--record': Proc(returncode=2, stdout=json.dumps({'watch_status':'non_trading_day',
                                'target_date': SNAPSHOT['date'], 'market_date':'2026-11-20', 'score_date':'2026-11-20'})),
                            '--review': Proc(stdout=ok_review()),
                            '11_daily_watch.py --json': Proc(stdout=ok_record()),
                            '16_paper_trade.py': Proc(stdout=ok_paper())}))
    assert run['status'] == 'skipped' and A['exit_code'](run['status']) == 2
    record = next(s for s in run['steps'] if s['name'] == '登记')
    assert record['status'] == 'skip' and '非交易日' in record['detail']
    assert not run['snapshot'] and run['gate'] is None
    assert [name for name, _ in calls] == ['01_fetch.py', '--record', '--review']
    assert '市场开关：未知' in run['report'] and 'sh601963' not in run['report']


def test_fetch_failure_stops_record(tmp_path):
    calls = []
    run = A['run_daily'](
        mode='record', serve_url='', runs_dir=tmp_path / 'runs', auto_dir=tmp_path / 'auto',
        runner=fake(calls, {'01_fetch.py': Proc(returncode=1, stderr='未完成 3 项，停止后续 record'),
                            '--record': Proc(stdout=ok_record())}))
    assert calls[0][0] == '01_fetch.py'  # 取数未通过不得登记
    assert all('--record' not in joined for _, joined in calls)
    assert run['status'] == 'failed' and A['exit_code'](run['status']) == 1
    assert '停止后续登记' in run['steps'][0]['detail']
    assert '未通过，按规则不登记' in run['steps'][1]['detail']


def test_stale_score_is_a_failure_not_a_holiday(tmp_path):
    run = A['run_daily'](
        mode='record', do_fetch=False, serve_url='', runs_dir=tmp_path / 'runs',
        auto_dir=tmp_path / 'auto',
        runner=fake([], {'--record': Proc(returncode=1, stdout=json.dumps({'watch_status':'stale_score',
                            'target_date': SNAPSHOT['date'], 'market_date': SNAPSHOT['date'], 'score_date':'2026-10-20'})),
                        '16_paper_trade.py': Proc(stdout=ok_paper('闸门关闭，不建仓（只列清单）'))}))
    assert run['status'] == 'failed'
    assert run['watch_status'] == 'stale_score' and '评分过期' in run['steps'][1]['detail']


def test_dry_run_is_offline_and_never_records(tmp_path):
    calls = []
    run = A['run_daily'](
        mode='dry', serve_url='', runs_dir=tmp_path / 'runs', auto_dir=tmp_path / 'auto',
        runner=fake(calls, {'11_daily_watch.py --json': Proc(stdout=ok_record()),
                        '16_paper_trade.py': Proc(stdout=ok_paper())}))
    assert [name for name, _ in calls] == ['11_daily_watch.py --json', '16_paper_trade.py']
    assert '--record' not in calls[0][1] and '01_fetch' not in calls[0][1]
    assert '--advice' in calls[1][1]  # 预览模式只出清单，不动模拟盘账户
    assert run['status'] == 'ok' and run['steps'][0]['status'] == 'skip'
    assert '预览模式不联网' in run['steps'][0]['detail']


def test_review_only_touches_nothing_else(tmp_path):
    calls = []
    run = A['run_daily'](
        mode='review', serve_url='', runs_dir=tmp_path / 'runs', auto_dir=tmp_path / 'auto',
        runner=fake(calls, {'--review': Proc(stdout=ok_review())}))
    assert [name for name, _ in calls] == ['--review']
    assert run['status'] == 'ok' and run['snapshot'] == {}
    assert run['review_text'] == '未到期 1；已复核 1；端点缺行情 0'


def test_runner_oserror_is_reported(tmp_path):
    def broken(cmd, cwd, timeout):
        raise FileNotFoundError('python not found')
    run = A['run_daily'](
        mode='record', serve_url='', runs_dir=tmp_path / 'runs', auto_dir=tmp_path / 'auto',
        runner=broken)
    assert run['status'] == 'failed' and '无法启动' in run['steps'][0]['detail']


def test_json_is_serialisable_and_history_keeps_one_header(tmp_path):
    runner = fake([], {'01_fetch.py': Proc(stdout='实际行情已新 1/1'),
                       '--record': Proc(stdout=ok_record()),
                       '--review': Proc(stdout=ok_review())})
    for _ in range(2):
        run = A['run_daily'](mode='record', serve_url='', runs_dir=tmp_path / 'runs',
                             auto_dir=tmp_path / 'auto', runner=runner)
    json.dumps(run, ensure_ascii=False)
    lines = (tmp_path / 'auto' / 'history.csv').read_text(encoding='utf-8').splitlines()
    assert sum(line.startswith('date,') for line in lines) == 1 and len(lines) == 3


def test_json_parser_survives_log_noise_before_payload():
    text = '模式：record；written\n{"snapshot": {"date": "x"}}\n尾巴'
    assert A['parse_json_output'](text)['snapshot']['date'] == 'x'
    assert A['parse_json_output']('[{"status": "pending"}]', list) == [{'status': 'pending'}]
    assert A['parse_json_output']('没有 JSON') == {} and A['parse_json_output']('', list) == []


@pytest.mark.parametrize('rc,state,expected', [(1,'missing_data','failed'), (1,'stale_score','failed'),
    (2,'not_closed','skip'), (2,'non_trading_day','skip'), (1,'not_closed','failed'),
    (0,'candidates','ok'), (0,'no_candidates','ok'), (0,'strategy_closed','ok'), (0,'other','failed')])
def test_watch_classification(rc, state, expected):
    p = json.loads(ok_record()); p['watch_status'] = state
    p['gate'] = p['snapshot']['gate'] = state != 'strategy_closed'
    if state == 'no_candidates':
        p['snapshot']['matches'] = []
    assert A['classify_watch'](rc, p, SNAPSHOT['date'])[0] == expected


@pytest.mark.parametrize('field,value', [('market_date','2026-11-20'),('target_date','2026-11-20'),
    ('score_date','2026-11-24'),('gate',None),('snapshot',{}),('watch_status','no_candidates')])
def test_mismatch_never_publishes(field, value):
    p = json.loads(ok_record()); p[field] = value
    assert A['classify_watch'](0,p,SNAPSHOT['date'])[0] == 'failed'


def test_report_flags_missing_snapshot_instead_of_inventing(tmp_path):
    run = A['run_daily'](
        mode='record', do_fetch=False, serve_url='', runs_dir=tmp_path / 'runs',
        auto_dir=tmp_path / 'auto',
        runner=fake([], {'--record': Proc(stdout='没有任何 JSON')}))
    assert '本次未取得观察快照' in run['report']
    assert '未取得复核结果' in run['report'] and run['status'] == 'failed'
    assert run['gate'] is None and not run['snapshot'] and not run['paper']


def test_steps_record_elapsed_time(tmp_path):
    run = A['run_daily'](
        mode='record', serve_url='', runs_dir=tmp_path / 'runs', auto_dir=tmp_path / 'auto',
        runner=fake([], {'01_fetch.py': Proc(stdout='实际行情已新 1/1'),
                         '--record': Proc(stdout=ok_record()),
                         '--review': Proc(stdout=ok_review())}))
    assert all(step['seconds'] >= 0 for step in run['steps'])
    report = A['build_report']({
        'date': '2026-11-23', 'started_at': '2026-11-23_030000', 'mode': 'record',
        'status': 'ok', 'steps': [{'name': '取数', 'status': 'ok', 'detail': '完成', 'seconds': 12.3}],
    })
    assert '12.3s）' in report


def test_legacy_report_is_not_a_mainboard_money_flow_list():
    report = A['build_report']({'date': '2026-11-30', 'target_date': '2026-11-25'})
    banner = report.split('## 步骤', 1)[0]
    assert '原趋势模型与模拟盘' in banner and '这不是次日主板资金候选名单' in banner
    assert '可能含创业板' in banner
    assert 'scripts/18_flow_watch.py --as-of 2026-11-25' in banner


def test_historical_preview_requires_separate_output():
    with pytest.raises(ValueError, match='独立输出目录'):
        A['run_daily'](mode='dry', target_date='2026-11-20')


def test_history_defaults_runs_to_selected_root(tmp_path):
    run = A['run_daily'](mode='dry', target_date='2026-11-20', auto_dir=tmp_path,
                         serve_url='', runner=fake([], {}))
    assert Path(run['run_dir']).parent == tmp_path / 'runs'
    assert (Path(run['run_dir']) / 'report.md').is_file()


@pytest.mark.parametrize('report_in_production', [True, False])
def test_history_rejects_either_output_under_production(tmp_path, monkeypatch, report_in_production):
    run_daily = A['run_daily']
    production = tmp_path / 'production'
    replay = tmp_path / 'replay'
    monkeypatch.setitem(run_daily.__globals__, 'AUTO_DIR', production)
    auto_dir, runs_dir = ((production / 'subdir', replay / 'runs') if report_in_production
                          else (replay, production / 'runs'))
    with pytest.raises(ValueError, match='独立输出目录'):
        run_daily(mode='dry', target_date='2026-11-20', auto_dir=auto_dir, runs_dir=runs_dir)
    assert not production.exists() and not replay.exists()


def test_interrupted_run_leaves_running_marker(tmp_path):
    """进程被强行终止时，run.json 应停在 running，而不是无声消失。"""
    def killed(cmd, cwd, timeout):
        raise RuntimeError('进程被终止')

    with pytest.raises(RuntimeError, match='进程被终止'):
        A['run_daily'](mode='record', serve_url='', runs_dir=tmp_path / 'runs',
                       auto_dir=tmp_path / 'auto', runner=killed)
    run_dir = next((tmp_path / 'runs').iterdir())
    marker = json.loads((run_dir / 'run.json').read_text(encoding='utf-8'))
    assert marker['status'] == 'running' and marker['mode'] == 'record'
    assert not (run_dir / 'report.md').exists()
