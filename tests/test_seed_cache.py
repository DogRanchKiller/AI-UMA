"""缓存补齐重试逻辑：验证重试、放弃、成功标记与超时归因，不真的联网。"""
import subprocess
from pathlib import Path
from runpy import run_path

F = run_path(str(Path(__file__).resolve().parents[1] / 'scripts/17_seed_cache.py'))
retry_until_ok = F['retry_until_ok']
last_summary = F['last_summary']


class Clock:
    """每次读表都往前走一点，避免真等。"""

    def __init__(self, step=1.0):
        self.now = 0.0
        self.step = step
        self.slept = []

    def mono(self):
        self.now += self.step
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def run(clock, codes, hours=1, interval=10):
    seen = []
    messages = []

    def attempt_fn(timeout):
        seen.append(timeout)
        return codes[min(len(seen), len(codes)) - 1]

    ok, tries, summary = retry_until_ok(
        attempt_fn, interval=interval, hours=hours, timeout=60,
        mono=clock.mono, sleep=clock.sleep, log_fn=messages.append,
    )
    return ok, tries, summary, seen, messages


def test_success_first_try_stops_immediately():
    clock = Clock()
    ok, tries, summary, seen, messages = run(clock, [(0, 'fetch | 目标 2026-11-20 全部已新')])
    assert ok is True and tries == 1 and clock.slept == []
    assert '全部已新' in summary
    assert any('SEED' not in m for m in messages)


def test_failure_retries_with_interval_until_success():
    clock = Clock()
    ok, tries, _summary, seen, messages = run(
        clock, [(1, 'fetch | 未完成 8 项'), (1, 'fetch | 未完成 3 项'), (0, 'fetch | ok')])
    assert ok is True and tries == 3
    assert clock.slept == [10, 10]
    assert all('后重试' in m for m in messages if '重试' in m)


def test_budget_exhaustion_gives_up():
    clock = Clock(step=600.0)
    ok, tries, summary, _seen, _messages = run(
        clock, [(1, 'fetch | 未完成 8 项')], hours=0.5, interval=60)
    assert ok is False and tries >= 1
    assert '未完成 8 项' in summary
    assert clock.slept == []          # 剩余预算不够再等一轮，直接放弃


def test_hours_budget_is_respected():
    clock = Clock(step=0.0)
    ok, tries, _s, _seen, messages = run(clock, [(1, 'x')], hours=2, interval=600)
    # 计时器不动时不能无限循环：间隔推进最终会耗尽 2 小时预算。
    assert ok is False
    assert len(clock.slept) >= 10
    assert messages


def test_timeout_is_reported_as_124():
    def boom(*a, **kw):
        raise subprocess.TimeoutExpired(cmd='x', timeout=5, output='partial')

    code, output = F['attempt'](5, boom)
    assert code == 124 and '上游阻塞' in output and 'partial' in output


def test_attempt_merges_stdout_and_stderr():
    class Proc:
        returncode = 1
        stdout = 'out line\n'
        stderr = 'err line\n'

    assert F['attempt'](5, lambda *a, **kw: Proc()) == (1, 'out line\nerr line\n')


def test_last_summary_prefers_conclusion_line():
    out = 'login success!\n2026-11-23 14:33:18,602 ERROR fetch | 未完成 2 项\nlogout success!'
    assert '未完成 2 项' in last_summary(out)
    assert last_summary('') == '（无输出）'
