"""收盘自动化：取数 → 登记观察 → 复核到期 → 生成报告。

这是把 `01_fetch.py` 与 `11_daily_watch.py` 串成一条可交给计划任务的流水线，
本身**不训练模型、不改 output/ 下的任何产物、不下单**。模型评分仍由
`02_build.py` 产生；M2 未发布前不在原目录重跑全量构建，因此每日流程只沿用
已有评分，评分满 `rebalance_every` 个交易日时由观察脚本自行拒绝发布。

    python scripts/15_auto_daily.py                # 取数 + 登记 + 复核 + 报告
    python scripts/15_auto_daily.py --dry-run      # 不联网、不登记，只预览并出报告
    python scripts/15_auto_daily.py --skip-fetch   # 用已缓存行情，只登记与复核
    python scripts/15_auto_daily.py --review-only  # 只复核已登记事件的到期表现
    python scripts/15_auto_daily.py --json         # 机器可读的本次结果

退出码：0 完成；2 非交易日（不算失败）；1 失败（含取数未完成、登记被拒）。
产物：data/auto/runs/<日期_时间>/ 下的各步骤日志与 report.md，
以及 data/auto/latest.json、data/auto/history.csv。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ashare.next_day_plan import observation_gate, plan_lines

AUTO_DIR = ROOT / 'data' / 'auto'
RUNS_DIR = AUTO_DIR / 'runs'
HISTORY = AUTO_DIR / 'history.csv'
SHANGHAI = timezone(timedelta(hours=8))

FETCH = 'scripts/01_fetch.py'
WATCH = 'scripts/11_daily_watch.py'
PAPER = 'scripts/16_paper_trade.py'

HISTORY_COLUMNS = [
    'date', 'started_at', 'mode', 'status', 'fetch', 'record', 'review',
    'score_date', 'score_age', 'gate', 'screened', 'matches', 'run_dir', 'note',
]

# 仅接受 11 的结构化当期结论，未知状态、旧日期和旧文本都不能触发记账。
WATCH_LABELS = {
    'missing_data': '行情或评分数据不足', 'stale_score': '评分过期，暂停筛选',
    'non_trading_day': '确知非交易日', 'not_closed': '目标尚未收盘',
    'strategy_closed': '市场开关关闭，仅作观察', 'candidates': '有有效观察候选',
    'no_candidates': '筛选完成，没有候选',
}
WATCH_OK = {'strategy_closed', 'candidates', 'no_candidates'}
WATCH_SKIP = {'non_trading_day', 'not_closed'}

LOG_NAMES = {'取数': '01_fetch', '登记': '11_record', '预览': '11_preview',
             '复核': '11_review', '模拟盘': '16_paper'}


@dataclass
class Step:
    """一个子进程步骤的结果。status ∈ ok / skip / failed。"""

    name: str
    status: str
    detail: str = ''
    rc: int | None = None
    log: str = ''
    payload: dict = field(default_factory=dict)
    seconds: float = 0.0


def now_shanghai() -> datetime:
    return datetime.now(SHANGHAI)


def _last_line(text: str) -> str:
    lines = [line.strip() for line in (text or '').splitlines() if line.strip()]
    return lines[-1] if lines else ''


def iso_day(value) -> str | None:
    try:
        day = datetime.strptime(value, '%Y-%m-%d').date().isoformat()
    except (ValueError, TypeError):
        return None
    return day if day == value else None


def classify_watch(rc: int, payload: dict, target_date: str) -> tuple[str, str]:
    """只接受对应目标日的结构化结论。快照日期、gate 和候选须互相印证。"""
    if payload.get('target_date') != target_date:
        return 'failed', '观察结果目标日期缺失或不符'
    state = payload.get('watch_status')
    if not isinstance(state, str) or state not in WATCH_LABELS:
        return 'failed', '未取得有效观察状态'
    detail = WATCH_LABELS[state]
    if payload.get('detail'):
        detail += '：' + str(payload['detail'])
    if rc == 2 and state in WATCH_SKIP:
        return 'skip', detail
    if rc or state not in WATCH_OK:
        return 'failed', detail
    snapshot = payload.get('snapshot')
    if not isinstance(snapshot, dict) or snapshot.get('date') != target_date or payload.get('market_date') != target_date:
        return 'failed', '观察快照或实际行情日期与目标不符'
    score = iso_day(payload.get('score_date'))
    if not score or score > target_date or snapshot.get('score_date') != score:
        return 'failed', '评分日期缺失、超出目标日或与快照不符'
    gate = state != 'strategy_closed'
    if snapshot.get('gate') is not gate or payload.get('gate') is not gate:
        return 'failed', '市场开关缺失或与观察状态不符'
    rows = snapshot.get('matches')
    if not isinstance(rows, list) or any(not isinstance(r, dict) or not {'code','name','rank'} <= r.keys() for r in rows):
        return 'failed', '观察候选名单不完整'
    if gate and bool(rows) != (state == 'candidates'):
        return 'failed', '观察名单与候选状态不符'
    return 'ok', detail


def classify_fetch(rc: int, output: str) -> tuple[str, str]:
    """取数必须全市场逐项覆盖才允许进入登记；其余一律视为未就绪。"""
    if rc == 0:
        done = [line.strip() for line in (output or '').splitlines() if '实际行情已新' in line]
        return 'ok', done[-1] if done else '全批校验通过'
    return 'failed', '取数未完成，停止后续登记：' + (_last_line(output) or f'退出码 {rc}')


def parse_json_output(output: str, want: type = dict):
    """从脚本输出里取出第一个完整 JSON 值；取不到返回空对象/空列表。"""
    decoder = json.JSONDecoder()
    opener = '{' if want is dict else '['
    text = (output or '').strip()
    pos = text.find(opener)
    while pos != -1:
        try:
            value, _ = decoder.raw_decode(text[pos:])
        except json.JSONDecodeError:
            pos = text.find(opener, pos + 1)
            continue
        if isinstance(value, want):
            return value
        pos = text.find(opener, pos + 1)
    return want()


def summarize_review(events) -> str:
    """复核结果只报计数，不在这里重算收益。"""
    if not isinstance(events, list):
        return '未取得复核结果'
    names = [('pending', '未到期'), ('complete', '已复核'), ('missing', '端点缺行情')]
    return '；'.join(
        f'{label} {sum(event.get("status") == key for event in events)}'
        for key, label in names
    )


def snapshot_lines(snapshot: dict) -> list[str]:
    """把观察快照压成报告里的几行，缺字段时不编造。"""
    if not snapshot:
        return ['- 本次未取得观察快照']
    gate = snapshot.get('gate')
    if type(gate) is not bool:
        return ['- 市场开关：未知，本期不列候选']
    gate_text = '开（仍不是买入指令）' if gate else '关（仅观察、不新建仓）'
    rows = snapshot.get('matches') or []
    lines = [
        f"- 评分已过 {snapshot.get('score_age')} 个交易日",
        f"- 市场开关：{gate_text}；有分数 {snapshot.get('ranked_count')} 只 → "
        f"前5% {snapshot.get('screened_count')} 只 → 达标 {len(rows)} 只",
    ]
    if rows:
        lines.append('- 原模型达标名单（非资金榜）：' + '、'.join(
            f"{row['code']} {row['name']}（第{row['rank']}名）" for row in rows))
    else:
        lines.append('- 原模型达标名单：无（不代表当日没有资金候选）')
    if snapshot.get('unknown'):
        lines.append('- 行情不足待核：' + '、'.join(snapshot['unknown']))
    return lines


def classify_paper(rc: int, output: str) -> tuple[str, str]:
    """模拟盘步骤：0 即完成，状态文字取自它自己的报告；非零按失败处理。"""
    if rc == 0:
        payload = parse_json_output(output)
        return 'ok', str(payload.get('status') or '模拟盘已更新')
    return 'failed', '模拟盘未完成：' + (_last_line(output) or f'退出码 {rc}')


def paper_section(payload: dict) -> list[str]:
    """把模拟盘结果压成报告里的操作单，缺字段就不写。"""
    if not payload:
        return ['', '## 今日操作单（模拟盘）', '', '- 本次未取得模拟盘结果']
    lines = ['', '## 今日操作单（模拟盘）', '',
             f"- {payload.get('status')}；截至 {payload.get('as_of')}，信号日 {payload.get('signal_date') or '无'}，"
             f"成交日 {payload.get('execution_date') or '无'}，待执行信号日 {payload.get('pending_signal_date') or '无'}",
             f"- 净值 {payload.get('equity')}，现金 {payload.get('cash')}"]
    buys = payload.get('buys') or []
    if buys:
        lines += ['', '| 买入 | 股数 | 价格 | 金额 | 权重 |', '| --- | ---: | ---: | ---: | ---: |']
        lines += [f"| {row['code']} {row['name']} | {row['shares']} | {row['price']:.2f} | "
                  f"{row['amount']:,.0f} | {row['weight_pct']:.2f}% |" for row in buys]
    else:
        lines.append('- 本期无买入动作')
    sells = payload.get('sells') or []
    if sells:
        lines.append('- 卖出：' + '、'.join(
            f"{row['code']} {row['shares']}股" for row in sells))
    for note in payload.get('notes') or []:
        lines.append(f'- {note}')
    return lines


def build_report(run: dict) -> str:
    """生成人读的 markdown 报告，和看板互相独立。"""
    day = run.get('target_date') or run.get('date')
    head = [
        f"# 原趋势模型与模拟盘收盘报告 {run.get('date')}",
        '',
        '> 这不是次日主板资金候选名单。下文按历史模型评分和趋势筛选，可能含创业板；不以主力净流入排序。',
        f'> 查看目标日资金名单：`python scripts/18_flow_watch.py --as-of {day}`。当日资金证据不足时不沿用旧名单。',
        '',
        f"- 运行时间：{run.get('started_at')}（上海）",
        f"- 模式：{run.get('mode')}",
        f"- 结果：{run.get('status')}",
        '',
        '## 步骤',
        '',
    ]
    head += [
        f"- {step['name']}：{step['status']} — {step['detail']}"
        + (f"（{step['seconds']}s）" if step.get('seconds') else '')
        for step in run.get('steps') or []
    ]
    state = WATCH_LABELS.get(run.get('watch_status'), '本次未执行观察筛选')
    body = ['', '## 原模型观察卡', '', f"- 状态：{state}",
            f"- 目标日 {run.get('target_date') or run.get('date')}，实际行情日 {run.get('market_date') or '未知'}，"
            f"评分日 {run.get('score_date') or '未知'}"]
    if not run.get('snapshot'):
        body.append('- 市场开关：未知')
    body.extend(snapshot_lines(run.get('snapshot') or {}))
    if run.get('snapshot'):
        body += ['', '## 原模型候选股次日收盘上涨统计', '']
        for row in run['snapshot']['matches']:
            stats = run.get('direction', {}).get(row['code'], {})
            body.append(f"- {row['name']}（{row['code']}）")
            if stats.get('up_rate') is not None:
                body.append(f"  - 同条件上涨 {stats['up_count']}/{stats['sample_count']}（{stats['up_rate']:.1%}），"
                            f"历史基线 {stats['baseline_up_count']}/{stats['baseline_count']}（{stats['baseline_rate']:.1%}）。")
            if stats.get('brier') is not None:
                body.append(f"  - 样本外 {stats['oos_count']} 日，Brier 误差 {stats['brier']:.5f}，"
                            f"基线 {stats['baseline_brier']:.5f}（越低越好）。")
            body.append('  - ' + (stats.get('note') or '缺少同日方向统计。'))
    if run.get('review_text'):
        body += ['', '## 到期复核', '', f"- {run['review_text']}"]
    body += paper_section(run.get('paper') or {})
    plan = run.get('next_day_plan')
    body += ['', '## 下一交易日模拟计划', '']
    if isinstance(plan, dict) and plan.get('as_of') == run.get('date'):
        body.extend(plan_lines(plan))
    else:
        body.append('- 本次未取得同日模拟计划。')
    tail = [
        '',
        '## 说明',
        '',
        '- 本流程不训练、不改 output/ 产物、不下单；看板只读已有产物，不会自动刷新。',
        '- 评分由 `scripts/02_build.py` 产生；M2 未发布前不在原目录重跑全量构建。',
    ]
    if run.get('serve_url'):
        tail.append(f"- 看板：{run['serve_url']}（{'在线' if run.get('serve_ok') else '未探测到在线'}）")
    return '\n'.join(head + body + tail) + '\n'


def write_history(path: Path, row: dict) -> None:
    """追加一行历史；首次写入时带表头，不重排已有内容。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open('a', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=HISTORY_COLUMNS, extrasaction='ignore')
        if new:
            writer.writeheader()
        writer.writerow({k: row.get(k, '') for k in HISTORY_COLUMNS})


def probe_serve(url: str, timeout: float = 1.5) -> bool:
    """看板是否在线；探测失败只影响报告文字，不影响流程结果。"""
    if not url:
        return False
    try:
        with urllib.request.urlopen(url + '/api/health', timeout=timeout) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _runner(cmd: list[str], cwd: Path, timeout: float | None):
    env = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONUTF8='1')
    return subprocess.run(
        cmd, cwd=str(cwd), capture_output=True, text=True,
        encoding='utf-8', errors='replace', env=env, timeout=timeout,
    )


def run_step(name: str, args: list[str], run_dir: Path, timeout: float | None,
             runner=_runner, target_date: str = '') -> Step:
    """跑一个脚本步骤。stdout 的结构化结果与 stderr 的诊断分开处理。"""
    cmd = [sys.executable, '-X', 'utf8', *args]
    started = time.monotonic()
    try:
        proc = runner(cmd, ROOT, timeout)
        stdout = proc.stdout or ''
        output = stdout + (proc.stderr or '')
        rc = proc.returncode
        payload = {}
        if name == '取数':
            status, detail = classify_fetch(rc, output)
        elif name == '复核':
            try:
                events = json.loads(stdout)
                if not isinstance(events, list) or not all(isinstance(e, dict) for e in events):
                    raise ValueError
            except ValueError:
                events = None
            status = 'ok' if rc == 0 and events is not None else 'failed'
            detail = '完成' if status == 'ok' else '未取得复核结果'
            if status == 'ok':
                payload = {'events': events}
        elif name == '模拟盘':
            payload = parse_json_output(stdout)
            status, detail = classify_paper(rc, output)
            if status == 'ok' and payload.get('as_of') != target_date:
                status, detail = 'failed', '模拟盘报告的结算目标日期缺失或不符'
            plan = payload.get('next_day_plan')
            if plan is not None and (not isinstance(plan, dict) or plan.get('as_of') != target_date):
                payload.pop('next_day_plan')
                status, detail = 'failed', '模拟计划日期缺失或不符'
        else:
            payload = parse_json_output(stdout)
            status, detail = classify_watch(rc, payload, target_date)
        step = Step(name, status, detail, rc, output, payload)
    except subprocess.TimeoutExpired:
        step = Step(name, 'failed', f'步骤超时（{timeout} 秒）未完成')
    except OSError as exc:  # 解释器或工作目录不可用
        step = Step(name, 'failed', f'无法启动：{exc}')
    step.seconds = round(time.monotonic() - started, 1)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / f'{LOG_NAMES[name]}.log').write_text(step.log or step.detail, encoding='utf-8')
    return step


def collect_steps(mode: str, do_fetch: bool, do_record: bool, do_review: bool,
                  run_dir: Path, timeout: float | None, runner,
                  do_paper: bool, target_date: str) -> tuple[list[Step], dict, str, dict]:
    """按规则决定跑哪些步骤，返回 (步骤, 观察快照, 复核摘要, 模拟盘结果)。"""
    steps: list[Step] = []
    snapshot: dict = {}
    review_text = ''
    paper_payload: dict = {}

    if mode == 'dry':
        fetch = Step('取数', 'skip', '预览模式不联网')
    elif mode == 'review':
        fetch = Step('取数', 'skip', '复核模式不取数')
    elif do_fetch:
        fetch = run_step('取数', [FETCH], run_dir, timeout, runner)
    else:
        fetch = Step('取数', 'skip', '按要求跳过取数，沿用已缓存行情')
    steps.append(fetch)

    label = '预览' if mode == 'dry' else '登记'
    if mode == 'review':
        steps.append(Step(label, 'skip', '复核模式不登记'))
    elif mode == 'record' and do_fetch and fetch.status != 'ok':
        steps.append(Step(label, 'skip', '取数未通过，按规则不登记'))
    elif mode == 'record' and not do_record:
        steps.append(Step(label, 'skip', '本次未要求登记'))
    else:
        args = [WATCH, '--record'] if mode == 'record' else [WATCH]
        args.extend(['--json', '--date', target_date])
        step = run_step(label, args, run_dir, timeout, runner, target_date)
        steps.append(step)
        payload = step.payload if step.payload.get('target_date') == target_date else {}
        if step.status == 'ok':
            snapshot = payload['snapshot']
        # 完整原始响应留在日志里；只把通过检查的当期快照提升到报告。
        estimates = payload.get('direction') or {}
        direction = {}
        if snapshot and isinstance(estimates, dict):
            for row in snapshot['matches']:
                stats = estimates.get(row['code'])
                if isinstance(stats, dict) and stats.get('as_of') == target_date:
                    direction[row['code']] = stats
        state = payload.get('watch_status')
        if step.status == 'failed' and state not in ('missing_data', 'stale_score'):
            state = 'missing_data'
        step.payload = {'direction': direction, 'watch_status': state, 'market_date': iso_day(payload.get('market_date')),
                        'score_date': iso_day(payload.get('score_date'))}

    if do_review and mode in ('record', 'review'):
        step = run_step('复核', [WATCH, '--review', '--json'], run_dir, timeout, runner)
        events = step.payload.get('events')
        review_text = summarize_review(events)
        if events is not None:
            (run_dir / 'review.json').write_text(
                json.dumps(events, ensure_ascii=False, indent=2), encoding='utf-8')
            step.payload = {'events': len(events)}
        steps.append(step)
    if not do_paper:
        steps.append(Step('模拟盘', 'skip', '本次未要求模拟盘'))
    elif mode == 'review':
        steps.append(Step('模拟盘', 'skip', '复核模式不动模拟盘账户'))
    elif not snapshot:
        steps.append(Step('模拟盘', 'skip', '当期观察未就绪，不推进账户'))
    else:
        # 16 自行读取并校验正式策略信号；观察名单不作为交易标的传入。
        args = [PAPER, '--as-of', target_date, '--json', '--plan',
                '--watch-gate', observation_gate(snapshot, target_date)]
        if mode == 'dry':
            preview = run_dir / 'watch-preview.json'
            preview.write_text(json.dumps({'snapshot': snapshot}, ensure_ascii=False), encoding='utf-8')
            args.extend(['--advice', '--watch-preview', str(preview.resolve())])
        step = run_step('模拟盘', args, run_dir, timeout, runner, target_date)
        steps.append(step)
        if step.status == 'ok':
            paper_payload = step.payload
            (run_dir / 'paper.json').write_text(
                json.dumps(paper_payload, ensure_ascii=False, indent=2), encoding='utf-8')
    return steps, snapshot, review_text, paper_payload


def run_daily(mode: str = 'record', do_fetch: bool = True, do_record: bool = True,
              do_review: bool = True, timeout: float | None = 3600.0,
              serve_url: str = 'http://127.0.0.1:8710', runner=_runner,
              runs_dir: Path | None = None, auto_dir: Path = AUTO_DIR,
              do_paper: bool = True, target_date: str | None = None) -> dict:
    """默认以启动时的上海日期为目标。历史目标仅用于只读行情预览。"""
    started = now_shanghai()
    today = started.date().isoformat()
    target = today if target_date is None else iso_day(target_date)
    if target is None or (target != today and mode != 'dry'):
        raise ValueError('目标须为 YYYY-MM-DD，指定历史日期仅支持 --dry-run')
    auto_dir = Path(auto_dir)
    run_root = auto_dir / 'runs' if runs_dir is None else Path(runs_dir)
    if target != today:
        production_root = AUTO_DIR.resolve()
        if any(path.resolve().is_relative_to(production_root) for path in (auto_dir, run_root)):
            raise ValueError('历史预览须使用独立输出目录保存报告和运行日志')
    stamp = started.strftime('%Y-%m-%d_%H%M%S_%f')
    run_dir = run_root / stamp
    run_dir.mkdir(parents=True, exist_ok=True)
    # 先落一个 running 标记：若进程被中途终止，事后仍能看出这次运行确实启动过。
    (run_dir / 'run.json').write_text(json.dumps(
        {'status': 'running', 'started_at': stamp, 'mode': mode,
         'note': '仍为 running 说明本次运行被中断，报告未生成'},
        ensure_ascii=False, indent=2), encoding='utf-8')
    steps, snapshot, review_text, paper_payload = collect_steps(
        mode, do_fetch, do_record, do_review, run_dir, timeout, runner, do_paper, target)

    gate_step = next(s for s in steps if s.name in ('登记', '预览'))
    watch_status = gate_step.payload.get('watch_status')
    if watch_status is None and steps[0].status == 'failed':
        watch_status = 'missing_data'
    if any(s.status == 'failed' for s in steps):
        status = 'failed'
    elif watch_status in WATCH_SKIP:
        status = 'skipped'
    else:
        status = 'ok'

    run = {
        'date': target, 'target_date': target, 'market_date': gate_step.payload.get('market_date'),
        'score_date': gate_step.payload.get('score_date'), 'gate': snapshot.get('gate'),
        'watch_status': watch_status, 'started_at': stamp, 'mode': mode,
        'status': status, 'steps': [{k: v for k, v in asdict(s).items() if k != 'log'} for s in steps], 'snapshot': snapshot,
        'review_text': review_text, 'serve_url': serve_url,
        'paper': paper_payload, 'direction': gate_step.payload.get('direction', {}),
        'next_day_plan': paper_payload.get('next_day_plan'),
        'serve_ok': probe_serve(serve_url) if serve_url else False,
        'run_dir': str(run_dir),
    }
    report = build_report(run)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / 'report.md').write_text(report, encoding='utf-8')
    (run_dir / 'run.json').write_text(
        json.dumps(run, ensure_ascii=False, indent=2), encoding='utf-8')
    Path(auto_dir).mkdir(parents=True, exist_ok=True)
    (Path(auto_dir) / 'latest.json').write_text(
        json.dumps(run, ensure_ascii=False, indent=2), encoding='utf-8')
    write_history(Path(auto_dir) / HISTORY.name, {
        'date': run['date'], 'started_at': stamp, 'mode': mode, 'status': status,
        'fetch': steps[0].status,
        'record': gate_step.status if gate_step else '',
        'review': next((s.status for s in steps if s.name == '复核'), ''),
        'score_date': snapshot.get('score_date', ''), 'score_age': snapshot.get('score_age', ''),
        'gate': snapshot.get('gate', ''), 'screened': snapshot.get('screened_count', ''),
        'matches': len(snapshot.get('matches') or []), 'run_dir': str(run_dir),
        'note': (next((s.detail for s in steps if s.status == 'failed'), '')
                 or str(paper_payload.get('status') or '')),
    })
    run['report'] = report
    return run


def exit_code(status: str) -> int:
    return {'ok': 0, 'skipped': 2}.get(status, 1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--dry-run', action='store_true', help='不联网、不登记，只预览并出报告')
    parser.add_argument('--skip-fetch', action='store_true', help='跳过取数，沿用已缓存行情')
    parser.add_argument('--review-only', action='store_true', help='只复核已登记事件的到期表现')
    parser.add_argument('--no-review', action='store_true', help='跳过到期复核')
    parser.add_argument('--no-paper', action='store_true', help='跳过模拟盘操作单')
    parser.add_argument('--timeout', type=float, default=3600.0, help='单步骤超时秒数，默认 3600')
    parser.add_argument('--serve-url', default='http://127.0.0.1:8710', help='看板地址，仅用于报告')
    parser.add_argument('--json', action='store_true', help='打印本次结果 JSON（含报告正文）')
    parser.add_argument('--date', help='只读历史预览的目标日 YYYY-MM-DD（配合 --dry-run）')
    parser.add_argument('--auto-dir', type=Path, default=AUTO_DIR, help='报告、历史及 runs 的根目录')
    args = parser.parse_args()
    if args.date and (not args.dry_run or not iso_day(args.date)):
        parser.error('--date 须配合 --dry-run，格式为 YYYY-MM-DD')

    if args.timeout <= 0:
        parser.error('--timeout 须为正数')
    mode = 'dry' if args.dry_run else ('review' if args.review_only else 'record')
    run = run_daily(
        mode=mode,
        do_fetch=not (args.skip_fetch or args.review_only),
        do_record=not args.dry_run,
        do_review=not args.no_review,
        timeout=args.timeout,
        serve_url=args.serve_url,
        do_paper=not args.no_paper, target_date=args.date,
        auto_dir=args.auto_dir,
    )
    if args.json:
        print(json.dumps(run, ensure_ascii=False, indent=2))
    else:
        print(run['report'], end='')
        print(f"报告：{Path(run['run_dir']) / 'report.md'}")
    return exit_code(run['status'])


if __name__ == '__main__':
    raise SystemExit(main())
