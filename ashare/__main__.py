"""命令行入口：python -m ashare <命令>

  close      盘后复盘（15:00 后；电脑晚开也行，会整理最近一个交易日）
  midday     午间资金快照（11:30–13:00）
  auction    早盘竞价对照（9:25–9:30）
  backfill   补最近 N 个交易日的复盘（默认 15）
  checkup    体检和规则实验：四种买点 2019 年以来的历史表现、各种买卖法（几分钟）

退出码：0 完成或本来就不该跑（非交易日、时间不对），1 出错。
"""
from __future__ import annotations

import argparse
import sys
import traceback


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
    args = p.parse_args(argv)

    from . import checkup, daily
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
