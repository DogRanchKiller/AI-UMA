"""价值观察的逐日原始口径。已保存的版本只读，简报只带差异。"""
from datetime import date, timedelta
import hashlib
import json
import math

from . import exchange_calendar, paths


def _number(x):
    return x if type(x) in (int, float) and math.isfinite(x) else None


def snapshot(day, stocks, selected):
    rows = {}
    for code, q in stocks.items():
        e, v = q.get('earnings') or {}, q.get('valuation') or {}
        rows[code] = dict(name=q['name'], period=e.get('period'), published=e.get('published'),
                          label=e.get('label'), source=e.get('source'), stale=bool(e.get('stale')),
                          profit=_number(e.get('profit')), yoy=_number(e.get('yoy')),
                          pe=_number(v.get('pe')), peSource=v.get('peSource'),
                          eps=_number(e.get('epsTtm')), rolling=_number(v.get('rollingPe')))
    return dict(day=day, rows=rows, selected=sorted(selected))


def _version(snap):
    text = json.dumps(snap, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))
    return hashlib.sha256(text.encode()).hexdigest(), text


def save(snap, write):
    folder = paths.DATA/'brief'/'value'/snap['day']
    version, text = _version(snap)
    file = folder/f'{version}.json'
    if not file.exists():
        write(text, file)
    write(version, folder/'latest.txt')


def _previous(day):
    prior = date.fromisoformat(day) - timedelta(days=1)
    while exchange_calendar.is_session(prior) is False:
        prior -= timedelta(days=1)
    if exchange_calendar.is_session(prior) is None:
        return None
    folder = paths.DATA/'brief'/'value'/str(prior)
    try:
        version = (folder/'latest.txt').read_text(encoding='utf8')
        if len(version) != 64 or any(c not in '0123456789abcdef' for c in version):
            return None
        raw = (folder/f'{version}.json').read_bytes()
        if hashlib.sha256(raw).hexdigest() != version:
            return None
        old = json.loads(raw)
        if old['day'] == str(prior):
            return old
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _change(a, b):
    if not a or not b:
        return '上日无个股资料' if not a else '今日无个股资料'
    reasons = []
    for when, r in [('上日', a), ('今日', b)]:
        if r['pe'] is None:
            reasons.append(when + '缺筛选用市盈率')
        if r['stale'] or None in (r['profit'], r['yoy']):
            reasons.append(when + '利润或同比待核')
    if a['period'] != b['period']:
        reasons.append('报告期变化')
    elif a['label'] != b['label'] and a['label'] and b['label']:
        reasons.append(f"{a['label']} → {b['label']}")
    elif a['source'] != b['source']:
        reasons.append('财报来源变化')
    elif a['period'] and _revised(a, b):
        reasons.append('同报告期数据变化，待核原文')
    if a['pe'] is not None and b['pe'] is not None and a['peSource'] != b['peSource']:
        reasons.append('市盈率来源变化')
    return '，'.join(reasons) or '筛选条件变化'


def _revised(a, b):
    return (any(a[k] != b[k] for k in ('published', 'profit', 'yoy')) or
            (a['eps'] is not None and b['eps'] is not None and a['eps'] != b['eps']))


def review(snap):
    rows = snap['rows']
    result = dict(quoted=sum(r['pe'] is not None and r['peSource'] == '腾讯' for r in rows.values()),
                  extra=sum(r['pe'] is None and r['rolling'] is not None for r in rows.values()),
                  previous=None, changes=[])
    old = _previous(snap['day'])
    if not old or not rows:
        return result
    before, after = set(old['selected']), set(snap['selected'])
    added, removed, retained = after-before, before-after, before & after
    result.update(previous=old['day'], added=len(added), removed=len(removed),
                  retained=len(retained), flips=0, switched=0)
    for code in sorted(rows.keys() | old['rows'].keys()):
        a, b = old['rows'].get(code), rows.get(code)
        flip = revised = switched = False
        if a and b and a['period'] and a['period'] == b['period']:
            comparable = a['yoy'] is not None and b['yoy'] is not None
            flip = comparable and a['yoy'] * b['yoy'] < 0
            switched = bool(a['label'] and b['label'] and a['label'] != b['label'])
            revised = a['source'] == b['source'] and a['label'] == b['label'] and _revised(a, b)
            result['switched'] += int(comparable and switched)
            result['flips'] += int(flip and switched)
        entered, left = code in added, code in removed
        if not (entered or left or flip or revised or (code in retained and switched)):
            continue
        state = '新列' if entered else '未列' if left else '同比反号' if flip else '财报复核'
        why = _change(a, b)
        if flip:
            why += f"，同比 {a['yoy']:+.2f}% → {b['yoy']:+.2f}%"
        result['changes'].append(dict(code=code, name=(b or a)['name'], state=state, reason=why))
    return result
