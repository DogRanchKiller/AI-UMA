"""盘前更新本机指数与缺档估值，再按已完成的收盘批次生成页面。"""
import json
import re

from . import local_refresh, overseas, paths, supplement_close


def main():
    if not paths.research_jobs():
        raise RuntimeError('未授权盘前研究任务')
    for name, status in overseas.refresh().items():
        print(name, status)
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
    raise SystemExit(main())
