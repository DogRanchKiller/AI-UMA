"""盘前更新本机指数与缺档估值，再按已完成的收盘批次生成页面。"""
import argparse
import json
import re

from . import local_refresh, overseas, paths, supplement_close


def main(*, indices_only=False):
    if not paths.research_jobs():
        raise RuntimeError('未授权盘前研究任务')
    for name, status in overseas.refresh().items():
        print(name, status)
    if indices_only:
        return 0
    page = paths.REPORTS / '个股分析.html'
    if page.is_file():
        try:
            match = re.search(r'id="stock-data">(.*?)</script>', page.read_text('utf-8'), re.S)
            if match:
                report = json.loads(match[1])
                print(supplement_close.refresh(report['day'], report['stocks']))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f'个股补充估值待核（{type(exc).__name__}）')
    return local_refresh.main()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--indices-only', action='store_true', help='仅在早班研究前采集指数')
    raise SystemExit(main(indices_only=parser.parse_args().indices_only))
