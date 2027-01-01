"""命令行入口：python -m ashare <命令>

  close      盘后复盘（15:00 后；电脑晚开也行，会整理最近一个交易日）
  midday     午间资金快照（11:30–13:00）
  auction    早盘竞价对照（9:25–9:30）
  reveal     本机收取锁定文件、揭晓人机选股并更新历史页
  factors    从本机存档重出因子研究中心和历史页
  discover   从存档重出主板发现、历史页和本机决策页
  backfill   补最近 N 个交易日的复盘（默认 15）
  checkup    体检和规则实验：四种买点 2019 年以来的历史表现、各种买卖法（几分钟）
  note       写一段点评到盘中页：note noon|close 文件（UTF-8 文本），写完更新盘中页和线上页
  password   设线上盘中页的密码（输入时不显示），设完推送一次
  live       重出盘中页并推送线上页（推送失败后手动补推）
  scorecard  只读存档生成统一成绩单（--out 输出目录；部分来源不可读时返回 2）

退出码：0 完成或本来就不该跑（非交易日、时间不对），1 出错。
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='python -m ashare', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('close')
    c.add_argument('--force', action='store_true', help='强制重做最近一个交易日，当天行情须等到 15:00 收盘')
    sub.add_parser('midday')
    sub.add_parser('auction')
    sub.add_parser('reveal').add_argument('--open', action='store_true', help='完成后打开本机历史页')
    sub.add_parser('factors')
    sub.add_parser('discover')
    b = sub.add_parser('backfill')
    b.add_argument('-n', type=int, default=15)
    b.add_argument('--force', action='store_true', help='已整理过的日子也重做')
    sub.add_parser('checkup')
    n = sub.add_parser('note')
    n.add_argument('slot', choices=['noon', 'close'], help='noon 午休，close 收盘后')
    n.add_argument('file', type=Path, help='点评文本，UTF-8')
    sub.add_parser('password')
    sub.add_parser('live')
    sub.add_parser('scorecard').add_argument('--out', type=Path, help='默认 data/scorecard')
    paper_cmd = sub.add_parser('paper').add_subparsers(dest='operation', required=True)
    for operation in ('pack', 'settle', 'order'):
        cmd = paper_cmd.add_parser(operation)
        cmd.add_argument('--account', choices=('A1', 'A2'), default='A1')
        if operation == 'order':
            cmd.add_argument('file', type=Path)
    args = p.parse_args(argv)
    if args.cmd == 'scorecard':
        from . import scorecard
        return scorecard.run(args.out)
    if sys.platform == 'linux':
        # 竞价、午间、冻结记账和文件时间都按同一个交易日解释，不改宿主机时区。
        os.environ['TZ'] = 'Asia/Shanghai'
        time.tzset()
    started = datetime.now()

    from . import backup, checkup, daily, duel, online, paths, run_status, user_picks
    from . import paper
    if args.cmd in ('password', 'live') and not paths.PUSH_ENABLED:
        p.error('独立目录试跑未启用发布；离线检查请用 python -m ashare.cloud verify')
    if args.cmd == 'discover':
        if not daily.write_discover_page(print):
            return 1
        if paths.private_jobs():
            from . import trend_research
            try:
                print(trend_research.refresh(paths.DATA, paths.REPORTS))
            except (OSError, ValueError, KeyError) as exc:
                print(f'趋势研究未更新：{type(exc).__name__} {str(exc)[:120]}')
        daily.write_history_page(local_only=True)
        print('已更新复盘/发现.html 和历史页。' + ('本机决策页：复盘/决策.html。' if paths.HOME == paths.ROOT else ''))
        return 0
    if args.cmd == 'factors':
        if not daily.write_factor_page(print):
            return 1
        daily.write_history_page(local_only=True)
        print('已更新本机复盘/因子研究.html 和历史页。')
        return 0
    if args.cmd == 'reveal':
        try:
            received = user_picks.collect(print)
            opened = duel.reveal(print)
            if opened and not paths.core_only():
                daily.write_factor_page(print)
            daily.write_history_page(local_only=True)
            print(f'收取 {received} 份，新揭晓 {opened} 晚。详见复盘/历史.html 的「人机选股」。')
            if args.open:
                import webbrowser
                webbrowser.open((paths.REPORTS / '历史.html').as_uri() + '#duel')
        except Exception as exc:
            print(f'人机选股：{exc}', file=sys.stderr)
            return 1
        return 0
    if args.cmd == 'paper':
        if paths.core_only():
            from . import day_status
            ready, reason = day_status.close_check(str(started.date()))
            if not ready:
                print(f'{reason}，不封包、不交单、不结算', file=sys.stderr)
                return 1
        sys.stdout.reconfigure(encoding='utf-8')
        sys.stderr.reconfigure(encoding='utf-8')
        try:
            if args.operation == 'order':
                print(paper.order(args.file, print, account=args.account))
                # 锁单以后马上重出模拟页，不然要等第二天收盘结算，当晚页面一直写「还没有单子」
                try:
                    paper.settle(print, account=args.account)
                    if not daily.refresh_live():
                        print('单子已收下，线上模拟页尚未更新。', file=sys.stderr)
                except Exception as exc:
                    print(f'单子已收下，重出模拟页失败：{exc}', file=sys.stderr)
            elif args.operation == 'pack':
                print(paper.pack(account=args.account))
            else:
                paper.settle(print, account=args.account)
        except daily.Skip as exc:
            print(f'跳过：{exc}')
        except Exception as exc:
            print(f'模拟账户：{exc}', file=sys.stderr)
            return 1
        return 0
    explicit_publish = args.cmd in ('password', 'live')
    backup_day = run_day = None
    source_path = None
    note_written = False
    result, msg = 'ok', '完成'
    token = daily.pending_refresh.set(False)
    try:
        if args.cmd == 'close':
            backup_day = run_day = daily.close(force=args.force)
            source_path = paths.day_dir(backup_day) / 'source.txt'
        elif args.cmd == 'midday':
            run_day = daily.midday()
            source_path = paths.day_dir(run_day) / 'midday_source.txt'
        elif args.cmd == 'auction':
            run_day = daily.auction()
        elif args.cmd == 'backfill':
            daily.backfill(args.n, args.force)
        elif args.cmd == 'checkup':
            checkup.main(daily.log)
            daily.write_doc_pages()
        elif args.cmd == 'note':
            raw = args.file.read_bytes()
            encoding = 'utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
            try:
                text = raw.decode(encoding).replace('\r\n', '\n').replace('\r', '\n')
            except UnicodeDecodeError:
                raise ValueError('点评文件要存成 UTF-8') from None
            daily.add_note(args.slot, text)
            note_written = True
        elif explicit_publish:
            if args.cmd == 'password':
                online.set_password()
                daily.log('线上页的密码设好了')
            daily.pending_refresh.set(True)
        if args.cmd in ('auction', 'midday') and paths.private_jobs() and not paths.core_only():
            try:
                from . import trend_research
                trend_research.intraday(run_day)
            except Exception as exc:
                daily.log(f'趋势盘中核对未更新：{type(exc).__name__} {str(exc)[:120]}')
        if source_path and source_path.is_file():
            msg = f'完成：{source_path.read_text(encoding="utf-8").strip()}'
    except daily.Skip as exc:
        daily.log(f'{args.cmd}：跳过，{exc}')
        result, msg = 'skip', str(exc)
    except Exception as exc:
        daily.log(f'{args.cmd}：出错 {type(exc).__name__}: {str(exc)[:300]}')
        result, msg = 'error', str(exc)
        traceback.print_exc()
    finally:
        refresh = daily.pending_refresh.get()
        daily.pending_refresh.reset(token)

    def record_result():
        try:
            run_status.record(args.cmd, result, msg)
        except Exception as exc:
            daily.log(f'记录 {args.cmd} 状态失败：{exc}')

    record_result()
    try:
        run_status.append_run(args.cmd, result, msg, started, run_day)
    except Exception as exc:
        daily.log(f'追加 {args.cmd} 运行记录失败：{exc}')
    def settle():
        try:
            paper.settle(daily.log)
        except Exception as exc:
            daily.log(f'模拟结算失败：{exc}')
            try:
                run_status.record('paper', 'error', str(exc))
            except Exception as status_exc:
                daily.log(f'记录模拟结算状态失败：{status_exc}')
        try:
            paper.settle(daily.log, account='A2')
        except Exception as exc:
            daily.log(f'A2 模拟结算失败：{exc}')
            try:
                run_status.record('paper-a2', 'error', str(exc))
            except Exception as status_exc:
                daily.log(f'记录 A2 模拟结算状态失败：{status_exc}')
    core = paths.core_only()
    if args.cmd == 'close' and result in ('ok', 'skip'):
        if not core:
            settle()
        try:
            user_picks.collect(daily.log)
            duel.reveal(daily.log)
        except Exception as exc:
            daily.log(f'收「锁定今晚所选」的文件失败：{exc}')
        if not core:
            daily.write_factor_page(daily.log)
            daily.write_discover_page(daily.log)
        elif paths.unified() and run_day == started.date():
            from . import discover
            try:
                daily.write_stock_page(discover.build(daily.load_info()), daily.log)
            except Exception as exc:
                daily.log(f'收盘个股截面未生成：{type(exc).__name__}: {exc}')
        if not core and paths.private_jobs() and result == 'ok':
            try:
                from . import trend_research
                daily.log('趋势研究 ' + trend_research.refresh(paths.DATA, paths.REPORTS))
            except Exception as exc:
                daily.log(f'趋势收盘核对未更新：{type(exc).__name__} {str(exc)[:120]}')
    if refresh:
        try:
            published = daily.refresh_live()
            if explicit_publish and not published:
                result, msg = 'error', '线上页没更新，手机上还是旧的'
                daily.log(msg)
                record_result()
        except Exception as exc:
            daily.log(f'更新盘中页失败：{exc}')
            result = 'error'
            msg = f'线上页没更新，手机上还是旧的：{exc}' if explicit_publish else str(exc)
            record_result()
    else:
        online.retry_pending(daily.log)
    if core and args.cmd == 'close':
        # refresh_live 写完本机盘中页才把「等盘中页」切到「已发布」。
        from . import day_seal, day_status
        day = str(started.date())
        ready, reason = day_status.close_check(day)
        if ready:
            verified = datetime.now().astimezone()
            if verified.date() == started.date():
                try:
                    day_seal.save(verified, closing=True)
                except (OSError, ValueError, KeyError) as exc:
                    daily.log(f'收盘封存失败：{exc}')
                    result, msg = 'error', '收盘封存失败'
                    record_result()
            settle()
        else:
            result, msg = 'error', f'{reason}，不结算、不交单'
            daily.log(msg)
            record_result()
    if (not core and args.cmd in ('auction', 'midday', 'close') and paths.research_jobs() and not daily.reports_only.get()
            and (paths.DATA/'evolution'/'runs').is_dir() and result != 'skip'):
        from . import evolution
        try:
            evolution.run('事件' if result == 'error' else None)
        except Exception as exc:
            daily.log(f'本机进化研究未更新：{type(exc).__name__}')
    backup.sync(daily.log, backup_day, note=note_written)
    try:
        if args.cmd != 'password' and (paths.REPORTS / '历史.html').is_file():
            daily.write_history_page()
    except Exception as exc:
        daily.log(f'刷新历史页失败：{exc}')
    return int(result == 'error')


if __name__ == '__main__':
    sys.exit(main())
