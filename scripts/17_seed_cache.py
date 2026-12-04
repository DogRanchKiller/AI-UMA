"""把全市场行情缓存（data/raw/baostock_raw_v1）补到最新，失败就退避重试。

BaoStock SDK 连接 public-api.baostock.com:10030，登录或读取行情时均可能中断。
本脚本按固定间隔重跑 01_fetch.py，沿用其默认数据源选择，直到整批
校验通过为止，并把每次尝试的结论追加到 data/auto/seed_cache.log，成功写
data/auto/SEED_OK。

		python scripts/17_seed_cache.py --interval 600 --hours 12

除了取数，没有别的副作用：不训练、不改 output/、不动计划任务。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
FETCH = ROOT / 'scripts' / '01_fetch.py'
LOG = ROOT / 'data' / 'auto' / 'seed_cache.log'
MARKER = ROOT / 'data' / 'auto' / 'SEED_OK'
# 单次尝试的硬上限：上游不可达时 01_fetch 会一直等 socket。
ATTEMPT_TIMEOUT = 1800


def log(message: str, *, path: Path = LOG) -> None:
    line = f'{datetime.now().astimezone():%Y-%m-%d %H:%M:%S} {message}'
    print(line, flush=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as handle:
        handle.write(line + '\n')


def last_summary(output: str) -> str:
    """取 01_fetch 的结论行，避免把整段日志写进记录。"""
    for line in reversed(output.splitlines()):
        if 'fetch |' in line or '状态分布' in line:
            return line.strip()[:300]
    return output.strip().splitlines()[-1][:300] if output.strip() else '（无输出）'


def attempt(timeout: int, run: Callable[..., subprocess.CompletedProcess] | None = None) -> tuple[int, str]:
    """跑一次 01_fetch.py，返回 (退出码, 合并输出)；超时记为 124。"""
    runner = run or subprocess.run
    try:
        proc = runner(
            [sys.executable, '-X', 'utf8', str(FETCH), '--workers', '4'],
            cwd=str(ROOT), capture_output=True, text=True, encoding='utf-8',
            errors='replace', timeout=timeout,
        )
        return proc.returncode, (proc.stdout or '') + (proc.stderr or '')
    except subprocess.TimeoutExpired as exc:
        got = exc.stdout if isinstance(exc.stdout, str) else ''
        return 124, got + f'\n（超过 {timeout} 秒未完成，判定上游阻塞）'


def retry_until_ok(
    attempt_fn: Callable[[int], tuple[int, str]],
    *,
    interval: int,
    hours: float,
    timeout: int,
    mono: Callable[[], float],
    sleep: Callable[[float], None],
    log_fn: Callable[[str], None],
) -> tuple[bool, int, str]:
    """按间隔重试直到成功或耗尽总时长；返回 (是否成功, 尝试次数, 最后一次结论)。"""
    deadline = mono() + hours * 3600
    tries = 0
    summary = ''
    while True:
        tries += 1
        started = mono()
        code, output = attempt_fn(timeout)
        used = mono() - started
        summary = last_summary(output)
        log_fn(f'第 {tries} 次尝试：exit={code} 用时 {used:.0f}s｜{summary}')
        if code == 0:
            return True, tries, summary
        if mono() + interval >= deadline:
            return False, tries, summary
        log_fn(f'{interval}s 后重试')
        sleep(interval)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--interval', type=int, default=600, help='两次尝试之间的间隔秒数')
    parser.add_argument('--hours', type=float, default=12.0, help='总共坚持多少小时')
    parser.add_argument('--timeout', type=int, default=ATTEMPT_TIMEOUT, help='单次尝试上限秒数')
    args = parser.parse_args(argv)
    if args.interval < 10 or args.hours <= 0:
        parser.error('--interval 至少 10 秒，--hours 必须为正')

    log(f'开始补齐缓存：间隔 {args.interval}s，总时长上限 {args.hours}h')
    ok, tries, summary = retry_until_ok(
        attempt, interval=args.interval, hours=args.hours, timeout=args.timeout,
        mono=time.monotonic, sleep=time.sleep, log_fn=log,
    )
    if ok:
        MARKER.parent.mkdir(parents=True, exist_ok=True)
        MARKER.write_text(f'{datetime.now().astimezone():%Y-%m-%d %H:%M:%S}\n',
                          encoding='utf-8')
        log(f'SEED_OK：整批校验通过（第 {tries} 次尝试）。')
        return 0
    log(f'放弃：{args.hours}h 内未通过（共 {tries} 次）。最后结论：{summary}')
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
