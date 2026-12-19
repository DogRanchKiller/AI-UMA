"""本机个股事后研究。从 D1 或历史重演原档摘取公开业务资料，回执与原始输入绑定。"""
import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone

from . import exchange_calendar, paths, scout_archive


def packet(day, code):
    target = exchange_calendar.next_session(date.fromisoformat(day))
    if not target or not re.fullmatch(r'(sh60|sz00)\d{4}', code):
        raise ValueError('日期或主板代码待核')
    file = paths.DATA / 'decision' / 'D1' / 'plans' / f'{target}.json'
    recovered = paths.DATA / 'supplement-close' / f'{day}-sources' / 'review-input.json'
    if not file.exists() and recovered.is_file():
        bundle = json.loads(recovered.read_bytes())
        if bundle['day'] != day or code not in bundle['stocks']:
            raise ValueError('与重建四榜资料不符')
        row = bundle['stocks'][code]
        name, facts = row['name'], row['facts']
        source = recovered.relative_to(paths.DATA).as_posix()
        return _packet(day, code, name, facts, source)
    plan = json.loads(file.read_bytes())
    if plan['day'] != day or plan['target'] != str(target):
        raise ValueError('预案日期不匹配')
    matches = [r for r in plan['rows'] if r['code'] == code]
    if matches:
        row, = matches
        name = row['name']
        facts = row['why'] + row['against'] + row['caution'] + row['missing']
        source = file.name
    else:
        # 只补 D1 未覆盖的候选。D1 原件重复或损坏时仍须隔离。
        versions = []
        for folder in (paths.DATA / 'scout' / day).glob('*'):
            if not folder.is_dir():
                continue
            record = scout_archive.load(day, folder.name)
            if record['mode'] == 'replay' and not record['changed']:
                versions.append(record)
        first = min(versions, key=lambda r: r['at'])
        packet_data = scout_archive.packet(first, code)
        name = packet_data['stock']['name']
        facts = ['D1 未覆盖，以下为历史重演的量价与行业资料。', *packet_data['evidence'], *packet_data['gaps']]
        source = f"scout/{day}/{first['version']}/scan.json"
    return _packet(day, code, name, facts, source)


def _packet(day, code, name, facts, source):
    if not isinstance(facts, list) or not all(type(s) is str and s.strip() for s in [name, *facts]) or not facts:
        raise ValueError('个股资料不完整')
    data = dict(day=day, code=code, name=name, facts=facts, file=source)
    return dict(data, digest=hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest())


def _review(item, data):
    if item['digest'] != data['digest'] or item['code'] != data['code']:
        raise ValueError('回执与资料不符')
    text = {k: item[k] for k in ('analyst', 'finding', 'counter', 'verify')}
    if any(type(s) is not str or not s.strip() for s in text.values()):
        raise ValueError('缺研究、反证或待核条件')
    return text


def records(day):
    notes, invalid = [], 0
    for file in sorted((paths.DATA / 'scout-reviews' / day).glob('*.json')):
        try:
            record = json.loads(file.read_bytes())
            data = packet(day, record['code'])
            at = datetime.fromisoformat(record['recorded'])
            if at.tzinfo is None or at.date() <= date.fromisoformat(day):
                raise ValueError('事后回执时间不符')
            notes.append(dict(**data, **_review(record, data), recorded=at.isoformat(timespec='seconds')))
        except (ValueError, KeyError, OSError, TypeError):
            invalid += 1
    return notes, invalid


def save(day, item):
    data = packet(day, item['code'])
    at = datetime.now(timezone(timedelta(hours=8)))
    if at.date() <= date.fromisoformat(day):
        raise ValueError('仅收录历史复盘')
    result = dict(_review(item, data), recorded=at.isoformat(), digest=data['digest'], code=data['code'])
    folder = paths.DATA / 'scout-reviews' / day
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f"{data['code']}-{at:%Y%m%d-%H%M%S-%f}.json"
    with file.open('x', encoding='utf-8') as output:
        json.dump(result, output, ensure_ascii=False)
    return file.name


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('pack', 'record'))
    parser.add_argument('day', type=lambda d: date.fromisoformat(d).isoformat())
    parser.add_argument('codes', nargs='*')
    args = parser.parse_args()
    if args.action == 'pack':
        for code in args.codes:
            print(json.dumps(packet(args.day, code), ensure_ascii=False))
    else:
        for item in json.load(sys.stdin):
            print(save(args.day, item))
