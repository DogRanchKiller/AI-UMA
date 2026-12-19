"""从已完成的本机收盘批次重建发现、决策、个股、问答、简报和研究页。"""
from . import daily, paths


def main():
    if paths.HOME != paths.ROOT or not paths.private_jobs():
        print('仅允许在本机私有任务目录重建')
        return 1
    token = daily.reports_only.set(True)
    try:
        if not daily.write_discover_page(print):
            return 1
        print(f'本机重建完成：发现、决策、个股分析、行情问答、盘中简报、AI研究、专项研究，输出到 {paths.REPORTS}')
        return 0
    finally:
        daily.reports_only.reset(token)


if __name__ == '__main__':
    raise SystemExit(main())
