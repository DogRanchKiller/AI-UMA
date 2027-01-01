"""统一版 20:15 初筛封存后，同日限时补采。只读公开市场名单。"""
from datetime import datetime
from hashlib import sha256
import json
import sys

from . import evo_store, link_history, minute, paths


def collect(day, task):
    from . import link_store, market_links, overseas, research_context, research_notices, scout

    now = datetime.now(minute.BJ)
    if not paths.unified() or str(now.date()) != day or not '20:15' <= now.strftime('%H:%M') < '20:45':
        raise ValueError('仅限统一版当日两次初筛之间')
    scan = json.loads((paths.DATA/'automation'/day/'2015-scout-local.json').read_bytes())
    if scan['day'] != day or not scan['ready'] or link_history._instant(scan['at']) > now:
        raise ValueError('缺当日初筛')
    folder = paths.DATA/'research-evidence'/day
    folder.mkdir(parents=True, exist_ok=True)
    if task == 'industry':
        import pandas as pd
        if all(q['current_industry'] for q in scan['universe'].values()):
            return
        names = pd.DataFrame.from_dict({c:{'name':q['name']} for c,q in scan['universe'].items()}, orient='index')
        snapshot = scout._industry_snapshot(day, names)
        record = dict(source='BaoStock 证监会行业分类', as_of=day, received=datetime.now(minute.BJ).isoformat(),
                      market_sha256=scan['market_sha256'], updated=snapshot.updateDate.to_dict(),
                      labels=snapshot.industry.to_dict())
        evo_store.seal(folder/'industry.json', dict(record, digest=evo_store.digest(record)))
    elif task == 'links':
        with link_store.database() as db:
            key, report = market_links.close_check(db, day)
            print(market_links.summary(key, report), flush=True)
    elif task == 'context':
        overseas.refresh()
        research_context.collect(day)
    elif task == 'commodities':
        import requests
        if (folder/'window.json').exists():
            return
        url, referer = next((u,r) for k,u,r in link_history._online(day, day) if k == 'sina')
        response = requests.get(url, headers={'Referer':referer}, timeout=(8, 15), allow_redirects=False)
        stamp = datetime.now(minute.BJ)
        raw = response.content
        if response.status_code != 200 or not link_history._sina(raw, stamp):
            raise ValueError('无可核汇率或商品报价')
        with (folder/'sina.txt').open('xb') as f:
            f.write(raw)
        evo_store.seal(folder/'window.json', dict(files=[dict(path='sina.txt', kind='sina', url=url,
                       day=day, received=stamp.isoformat(), sha256=sha256(raw).hexdigest())]))
    elif task == 'notice':
        # 一批巨潮原件供复核，按初筛原顺序去重，不改变名单排序。
        codes = list(dict.fromkeys(r['code'] for r in scan['candidates']))[:10]
        if codes:
            research_notices.collect(day, {c:scan['universe'][c]['name'] for c in codes})
    else:
        raise ValueError('未知补采项')


if __name__ == '__main__':
    collect(*sys.argv[1:])
