"""从已完成的本机收盘批次重建发现、决策、个股、问答、简报和研究页。"""
from . import daily, paths


def main():
    if not paths.research_jobs():
        print('未授权研究重建')
        return 1
    token = daily.reports_only.set(True)
    try:
        if not daily.write_discover_page(print):
            return 1
        print(f'研究重建完成，输出到 {paths.REPORTS}')
        return 0
    finally:
        daily.reports_only.reset(token)


if __name__ == '__main__':
    raise SystemExit(main())
