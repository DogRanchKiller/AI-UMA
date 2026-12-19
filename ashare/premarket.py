"""盘前更新本机指数与缺档估值，再按已完成的收盘批次生成页面。"""
import json
import re

from . import local_refresh, overseas, paths, supplement_close


def main():
    if paths.HOME != paths.ROOT or not paths.private_jobs():
        raise RuntimeError('仅限本机私有任务目录')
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
