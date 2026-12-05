"""命令行入口：python -m ashare <命令>

  close      盘后复盘（15:00 后；电脑晚开也行，会整理最近一个交易日）
  midday     午间资金快照（11:30–13:00）
  auction    早盘竞价对照（9:25–9:30）
  backfill   补最近 N 个交易日的复盘（默认 15）
  checkup    体检和规则实验：四种买点 2019 年以来的历史表现、各种买卖法（几分钟）
  note       写一段点评到盘中页：note noon|close 文件（UTF-8 文本），写完更新盘中页和线上页
  password   设线上盘中页的密码（输入时不显示），设完推送一次
  live       重出盘中页并推送线上页（推送失败后手动补推）

退出码：0 完成或本来就不该跑（非交易日、时间不对），1 出错。
"""
from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='python -m ashare', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('close')
    c.add_argument('--force', action='store_true', help='不检查时间，强制重做最近一个交易日')
    sub.add_parser('midday')
    sub.add_parser('auction')
    b = sub.add_parser('backfill')
    b.add_argument('-n', type=int, default=15)
    b.add_argument('--force', action='store_true', help='已整理过的日子也重做')
    sub.add_parser('checkup')
    n = sub.add_parser('note')
    n.add_argument('slot', choices=['noon', 'close'], help='noon 午休，close 收盘后')
    n.add_argument('file', type=Path, help='点评文本，UTF-8')
    sub.add_parser('password')
    sub.add_parser('live')
    args = p.parse_args(argv)

    from . import checkup, daily, online
    if args.cmd == 'password':
        try:
            online.set_password()
        except ValueError as exc:
            print(exc)
            return 1
        daily.log('线上页的密码设好了')
    try:
        if args.cmd == 'close':
            daily.close(force=args.force)
        elif args.cmd == 'midday':
            daily.midday()
        elif args.cmd == 'auction':
            daily.auction()
        elif args.cmd == 'backfill':
            daily.backfill(args.n, args.force)
        elif args.cmd == 'checkup':
            checkup.main(daily.log)
        elif args.cmd == 'note':
            daily.add_note(args.slot, args.file.read_text(encoding='utf-8-sig'))
        elif args.cmd in ('password', 'live') and not daily.refresh_live():
            return 1
    except daily.Skip as exc:
        daily.log(f'{args.cmd}：跳过，{exc}')
        return 0
    except Exception as exc:
        daily.log(f'{args.cmd}：出错 {type(exc).__name__}: {str(exc)[:300]}')
        traceback.print_exc()
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
