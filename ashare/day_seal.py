"""主线原件按内容留存。核验只读对象库，不把可改写的来源当成旧批次。"""
from datetime import date
import hashlib
import json

from . import exchange_calendar, paths


def _files(day, closing):
    names = [f'daily/{day}/{name}' for name in ('market.csv','summary.json','picks.csv','source.txt',
                                                'zt.csv','zb.csv','dt.csv','yzt.csv')]
    names.append(f'recs/{day}.json')
    if not closing:
        for folder in ('paper','paper-a2'):
            names.extend((f'{folder}/orders/{day}.json', f'{folder}/inputs/{day}/manifest.json'))
        target = exchange_calendar.next_session(date.fromisoformat(day))
        if target:
            names.append(f'decision/D1/plans/{target}.json')
        names.append(f'decision/D1/book/{day}.json')
        card = paths.DATA/'scorecard/scorecard.json'
        from . import automation
        if automation._read(card).get('through') == day:
            names.extend(('scorecard/scorecard.json','scorecard/成绩单.md'))
    return names


def save(now, *, closing=False):
    day = str(now.date())
    root = paths.DATA/'mainline'
    folder, objects = root/day, root/'objects'
    if closing:
        if not '18:00' <= now.strftime('%H:%M') < '21:40':
            return None
        for path in folder.glob('[0-9][0-9][0-9][0-9].json'):
            if json.loads(path.read_bytes())['closing']:
                return path
    folder.mkdir(parents=True, exist_ok=True)
    objects.mkdir(exist_ok=True)
    files, missing = {}, []
    for name in _files(day, closing):
        path = paths.DATA/name
        if not path.is_file():
            missing.append(name)
            continue
        content = path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        obj = objects/digest
        if not obj.exists():
            with obj.open('xb') as stream:
                stream.write(content)
        files[name] = dict(size=len(content), sha256=digest)
    manifest = dict(day=day, closing=closing, files=files, missing=missing)
    prior = max(folder.glob('[0-9][0-9][0-9][0-9].json'), default=None)
    if prior:
        saved = json.loads(prior.read_bytes())
        if all(saved.get(k) == v for k,v in manifest.items()):
            return prior
    target = folder/f'{now:%H%M}.json'
    with target.open('x', encoding='utf8') as stream:
        json.dump(dict(manifest, sealed=now.isoformat()), stream, ensure_ascii=False, indent=2)
    return target


def check(day):
    root = paths.DATA/'mainline'
    manifests = sorted((root/day).glob('[0-9][0-9][0-9][0-9].json'))
    if not manifests:
        return False, '缺当日清单'
    seen = set()
    closing = False
    for path in manifests:
        item = json.loads(path.read_bytes())
        if item['day'] != day or not item['files']:
            return False, f'{path.name} 日期不符或为空'
        closing |= item['closing']
        for name, entry in item['files'].items():
            digest = entry['sha256']
            obj = root/'objects'/digest
            if not obj.is_file() or obj.stat().st_size != entry['size']:
                return False, f'{path.name} {name} 对象缺失或大小不符'
            if digest not in seen and hashlib.sha256(obj.read_bytes()).hexdigest() != digest:
                return False, f'{path.name} {name} 摘要不符'
            seen.add(digest)
    gaps = []
    if not closing:
        gaps.append('缺收盘清单')
    if item['closing']:
        gaps.append('缺日终清单')
    else:
        required = set(_files(day, True))
        gaps.extend(name for name in _files(day, False) if name not in item['files']
                    and (name in required or (paths.DATA/name).is_file()))
    return not gaps, '、'.join(gaps) or f'{len(manifests)} 份清单，{len(seen)} 件原件摘要相符'
