"""让同一项目的新主会话从交接文件继续已授权的工作。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
TRACK = ROOT / 'data' / 'phase_progress' / 'upgrade.json'
WATCH_INSTRUCTIONS = (' 已有自动中断巡查。认领本阶段交接后用 Python312 -X utf8 scripts/camber_next_phase.py --track 本阶段交接路径 阶段目标 更新断点。'
                      '按 2334 的八阶段总目标连续推进，先完成本机，云地对接及 Git 最新版核验仅在最后进行。最终阶段结束用 --finish-watch 收尾。')


def find_cli():
    if path := shutil.which("Camber-cli"):
        return path
    installed = Path(os.environ["APPDATA"]) / "com.stan.agent" / "cli"
    path = max(installed.glob("*/Camber-cli.exe"), key=lambda p: p.stat().st_mtime, default=None)
    if path is None:
        raise ValueError("找不到 Camber-cli，请核对本机 Camber 安装路径。")
    return str(path)


def api(cli, method, route, body=None):
    command = [cli, "api", method, route]
    if body is not None:
        command.extend(["--data", json.dumps(body, ensure_ascii=True)])
    reply = subprocess.run(command, capture_output=True, encoding="utf-8", timeout=30)
    if reply.returncode:
        raise ValueError(f"Camber 未确认 {method} {route}（退出码 {reply.returncode}）。")
    payload = json.loads(reply.stdout)
    return payload.get('data', payload) if isinstance(payload, dict) else payload


def _note(handoff):
    note = (ROOT / handoff).resolve()
    if not note.is_relative_to(ROOT / "docs" / "handoff") or note.suffix.lower() != ".md" or not note.is_file():
        raise ValueError("请指定本项目 docs/handoff 下已写好的 Markdown 交接。")
    if not note.read_text(encoding="utf-8-sig").strip():
        raise ValueError("请先写好交接和下一阶段目标。")
    return note


def _tracked():
    return json.loads(TRACK.read_bytes()) if TRACK.is_file() else {}


def _save(state):
    TRACK.parent.mkdir(parents=True, exist_ok=True)
    tmp = TRACK.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(TRACK)


def _source(cli, source_id):
    if not source_id:
        raise ValueError("请从 Camber 主会话的 shell 调用。")
    source = api(cli, "get", f"/api/session/{source_id}")
    if source.get("parentID") or Path(source["location"]["directory"]).resolve() != ROOT:
        raise ValueError("请由这份交接所在项目的主会话发起接力。")
    return source


def _key(note, recovery_id=None):
    identity = os.path.normcase(str(note)) + (':recover:' + recovery_id if recovery_id else '')
    return hashlib.sha256(identity.encode('utf-8')).hexdigest()[:32]


def _outcome(cli, sid):
    recent = api(cli, 'get', f'/api/session/{sid}/message?limit=2&order=desc')
    if not recent or recent[0]['type'] != 'idle':
        return '等待执行回执', None
    outcome = recent[0].get('outcome')
    errors = [(m.get('error') or {}).get('type') for m in recent]
    if 'aborted' in errors:
        return '人工停止', None
    # 同一轮报错后宿主可能紧接着再写一条空闲成功，二者之间没有新一轮消息。
    if (outcome == 'succeeded' and len(recent) == 2 and recent[1]['type'] == 'idle'
            and recent[1].get('outcome') == 'failed' and errors[1]):
        return 'failed', errors[1]
    if outcome == 'failed' or (outcome == 'interrupted' and 'compaction.interrupted' in errors):
        return outcome, errors[0] or errors[-1] or 'failed'
    return outcome, None


def track(handoff, goal, report=None):
    sid = os.environ.get('OPENCODE_SESSION_ID')
    cli = find_cli()
    _source(cli, sid)
    note = _note(handoff).relative_to(ROOT).as_posix()
    old = _tracked()
    if old.get('watch') and old['session'] != sid:
        owner = old['session']
        _source(cli, owner)
        active = api(cli, 'get', '/api/session/active')
        if (owner in active or old['handoff'] != note or not _outcome(cli, owner)[1]
                or any('ses_' + _key(_note(note), suffix) in active for suffix in (None, owner))
                or old != _tracked()):
            raise ValueError('已有在办断点，仅允许接管同一阶段已确认报错且无人接续的窗口。')
    if report:
        _source(cli, report)
    _save(dict(watch=True, session=sid, handoff=note, goal=goal, report=report or old.get('report',sid),
               retries=old.get('retries', 0) if old.get('watch') else 0))
    return sid


def start_next_phase(handoff, goal, *, resume=True, recovery=None, dispatch=None):
    note = _note(handoff)
    goal = goal.strip()
    if not goal:
        raise ValueError('请指定下一阶段目标。')
    prior = recovery or dispatch
    source_id = prior['session'] if prior else os.environ.get('OPENCODE_SESSION_ID')
    cli = find_cli()
    source = _source(cli, source_id)
    state = _tracked()
    if prior and state != prior:
        raise ValueError('接力状态已更新，停止旧窗口恢复。')

    # Camber 的两个 POST 都接受固定 ID。送达回执丢失时，重跑同一份交接仍只有一条任务。
    key = _key(note, source_id if recovery else None)
    successor, message = f"ses_{key}", f"msg_{key}"
    if successor == source_id:
        raise ValueError("当前会话已经接过这份交接。")
    if state.get('watch') and state['session'] != source_id:
        if state['session'] == successor and state.get('previous') == source_id and state['goal'] == goal:
            return successor
        raise ValueError('已有其他执行窗口接管，停止旧窗口接力。')
    title = f"断点恢复 · {goal}" if recovery else f"接力 · {goal}"
    settings = {k: source[k] for k in ("agent", "model", "location", "permissions") if k in source}
    created = api(cli, "post", "/api/session", {"id": successor, "title": title, **settings})
    if created["id"] != successor or created["title"] != title:
        raise ValueError("这份交接已有其他接班目标，请核对会话列表。")
    relative = note.relative_to(ROOT).as_posix()
    text = f"继续用户已授权的下一阶段『{goal}』。先读 {relative}，按里面的验收条件完成。"
    if recovery:
        text = (f"用户要求报错后在新窗口继续『{goal}』。前一执行会话 {source_id} 出错。先读 {relative}，"
                "找到本阶段在办交接，核对落盘改动、实际进程和回执，从断点继续；勿重做已通过项、重复开窗或重复发布。")
    if state.get('watch') and state['session'] == source_id:
        text += WATCH_INSTRUCTIONS
        if resume and not prior:
            # 请求已送达但旧窗口未能保存回执时，巡查仍须重用原接班 ID。
            state = {**state, 'dispatch': dict(handoff=relative, goal=goal)}
            _save(state)
    receipt = api(cli, "post", f"/api/session/{successor}/prompt", {"id": message, "text": text, "resume": resume})
    if receipt["id"] != message:
        raise ValueError("未收到预期的任务回执，请用同一份交接和目标重试。")
    if resume and state.get('watch') and state['session'] == source_id and state == _tracked():
        _save(dict(watch=True, session=successor, handoff=relative, goal=goal, previous=source_id, report=state['report'],
                   message=message, retries=state['retries'] + 1 if recovery else 0))
    return successor


def watch():
    state = _tracked()
    if not state.get('watch'):
        return '未巡查'
    sid, cli = state['session'], find_cli()
    active = api(cli, 'get', '/api/session/active')
    if sid in active:
        return f'执行中 {sid}'
    outcome, error = _outcome(cli, sid)
    if not error:
        if outcome in ('人工停止', 'aborted', 'cancelled') and state == _tracked():
            _save({**state, 'watch': False})
        return f'{outcome} {sid}'
    if state.get('dispatch'):
        return '已补核接班 ' + start_next_phase(**state['dispatch'], dispatch=state)
    next_id = 'ses_' + _key(_note(state['handoff']))
    if next_id in active:
        return '接班窗口已在执行'
    if state['retries'] >= 2:
        # 同一阶段连续失败不能无限开窗口，回到最初的进度入口呈报。
        message = 'msg_' + hashlib.sha256(('alert:' + sid).encode()).hexdigest()[:32]
        receipt = api(cli, 'post', f"/api/session/{state['report']}/prompt", {
            'id':message, 'text':f"八阶段执行会话 {sid} 连续恢复后仍报错（{error}）。请核对 {state['handoff']} 和实际故障，向用户报告卡点；巡查已暂停，勿重复开窗。"})
        if receipt['id'] == message and state == _tracked():
            _save({**state, 'watch':False, 'failure':error})
        return f'连续失败 {sid}'
    return '已续接 ' + start_next_phase(state['handoff'], state['goal'], recovery=state)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("handoff", nargs='?', help="docs/handoff 下本阶段的交接路径")
    parser.add_argument("goal", nargs='?', help="已获授权的下一阶段目标")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--watch', action='store_true', help='仅恢复已登记的异常退出窗口')
    mode.add_argument('--track', action='store_true', help='登记当前执行窗口和断点')
    parser.add_argument('--report', help='异常连续未解决时回报的项目主窗口')
    mode.add_argument('--finish-watch', action='store_true', help='最后阶段收尾，结束本轮巡查')
    args = parser.parse_args()
    try:
        if args.watch:
            print(watch())
        elif args.finish_watch:
            state = _tracked()
            if state['session'] != os.environ.get('OPENCODE_SESSION_ID'):
                raise ValueError('仅由在办窗口结束巡查。')
            _save({**state, 'watch':False})
        elif not args.handoff or not args.goal:
            parser.error('请指定交接和目标。')
        elif args.track:
            print(track(args.handoff, args.goal, args.report))
        else:
            print(start_next_phase(args.handoff, args.goal))
    except (ValueError, KeyError, OSError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"接力未确认，可用同一路径和目标核对或重试。{exc}\n")
