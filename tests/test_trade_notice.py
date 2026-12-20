from datetime import datetime
import subprocess
from unittest.mock import Mock

import pytest

from ashare import trade_notice
from ashare.trading import BJ, Journal


NOW = datetime(2026, 12, 18, 10, tzinfo=BJ)


@pytest.fixture
def run(monkeypatch):
    mock = Mock()
    monkeypatch.setattr(trade_notice.subprocess, 'run', mock)
    return mock


def test_empty_then_submit_only_count_without_ack(tmp_path, run):
    journal = Journal(tmp_path / 'journal', NOW)
    assert trade_notice.dispatch(journal) == dict(status='empty', pending=0)
    run.assert_not_called()
    journal.record('合成事件甲', note='不应传给系统')
    journal.record('合成事件乙')
    assert trade_notice.dispatch(journal) == dict(status='submitted', pending=2)
    run.assert_called_once()
    args = run.call_args.args[0]
    assert args[0].endswith('powershell.exe')
    assert '有 2 条提醒待确认' in args[-1]
    assert '合成事件' not in str(run.call_args) and '不应传给系统' not in str(run.call_args)
    assert run.call_args.kwargs['check'] is True
    assert journal.pending == {1: '合成事件甲', 2: '合成事件乙'}
    replay = Journal(journal.root, NOW)
    assert replay.pending == journal.pending and replay.seq == journal.seq == 2
    assert trade_notice.dispatch(replay) == dict(status='unchanged', pending=2)
    run.assert_called_once()


def test_only_new_events_trigger_another_batch(tmp_path, run):
    journal = Journal(tmp_path, NOW)
    journal.record('甲')
    journal.record('乙')
    trade_notice.dispatch(journal)
    journal.record('ack', ack=2)
    assert trade_notice.dispatch(journal) == dict(status='unchanged', pending=1)
    journal.record('丙')
    assert trade_notice.dispatch(journal) == dict(status='submitted', pending=2)
    assert run.call_args_list[0] == run.call_args_list[1]
    journal.record('ack', ack=1)
    journal.record('ack', ack=4)
    assert trade_notice.dispatch(journal) == dict(status='empty', pending=0)
    assert run.call_count == 2


@pytest.mark.parametrize('error', [FileNotFoundError(), subprocess.CalledProcessError(1, 'powershell'),
                                   subprocess.TimeoutExpired('powershell', 10)])
def test_failed_submission_can_retry_after_restart(tmp_path, run, error):
    journal = Journal(tmp_path, NOW)
    journal.record('甲')
    run.side_effect = [error, None]
    assert trade_notice.dispatch(journal) == dict(status='failed', pending=1)
    replay = Journal(tmp_path, NOW)
    assert trade_notice.dispatch(replay) == dict(status='submitted', pending=1)
    assert trade_notice.dispatch(replay) == dict(status='unchanged', pending=1)
    assert replay.pending == {1: '甲'} and run.call_count == 2


def test_overlapping_dispatch_submits_once(tmp_path, run):
    journal = Journal(tmp_path, NOW)
    journal.record('甲')

    def overlap(*args, **kwargs):
        assert trade_notice.dispatch(Journal(tmp_path, NOW)) == dict(status='failed', pending=1)

    run.side_effect = overlap
    assert trade_notice.dispatch(journal) == dict(status='submitted', pending=1)
    run.assert_called_once()
