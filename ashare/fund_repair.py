"""香港晚间恢复：只补已经发布的同日 ETF 净值，保留股票研究的原始采集时间。"""
from datetime import datetime
import json

from . import daily, decision_feed as feed, decision_sim, paths


def fill_nav(day):
    """由持有决策锁的恢复任务调用。净值更新不触发重新选股或封存。"""
    now = datetime.now(feed.BJ)
    if (str(now.date()) != day or decision_sim.sealed_extra(day, ()) is not None
            or any((paths.DATA/'scout'/day).glob('*/scan.json'))):
        return False
    batch = feed.read(day, previous_funds=False)
    stamp = feed.batch_time(batch.get('updated'))
    if not stamp or str(stamp.date()) != day:
        return False

    def attempt(label, fn):
        try:
            return fn()
        except feed.ERRORS as exc:
            daily.log(f'{label} 补查未取得当日有效净值：{type(exc).__name__}')

    filled = []
    for fund in feed.allocation.build(day)['funds']:
        code = fund['code']
        row = batch['funds'].get(code, {}).get(day)
        if not row or not row[0] or row[1] is not None or not row[2]:
            continue
        primary, other = feed._nav(code, day, day, {day}, attempt)
        if day not in primary and day not in other:
            continue
        row[1] = primary.get(day, other.get(day))
        row[4:] = ['新浪' if day in primary else '同花顺']
        filled.append(code)
    at = datetime.now(feed.BJ)
    if not filled or str(at.date()) != day:
        return False
    resolved = {f'{code} 净值待公布或未取到' for code in filled}
    batch['failures'] = [item for item in batch.get('failures', []) if item not in resolved]
    batch.setdefault('navUpdated', {}).update(dict.fromkeys(filled, at.isoformat(timespec='seconds')))
    daily._write_text(json.dumps(batch, ensure_ascii=False, allow_nan=False), paths.DATA/'decision'/f'{day}.json')
    daily.log(f'{day} 补入迟到净值：' + '、'.join(filled))
    return True
