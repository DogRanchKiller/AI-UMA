"""阶段 4 的历史截面。只读研究存档，不用现有股票信息补历史。"""
from __future__ import annotations

import gzip
import json
from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta

import pandas as pd

from .. import board


def read_json(path):
    try:
        with (gzip.open if path.suffix == '.gz' else open)(path, 'rt', encoding='utf-8-sig') as f:
            return json.load(f)
    except (OSError, EOFError, ValueError):
        return None


def industries(root, calendar):
    """按发布日或查询截面日向后用，最久一年；来源各自独立更新。"""
    by_day = defaultdict(dict)
    for directory, name in [('csrc', '证监会季表'), ('bao', 'BaoStock历史行业')]:
        for file in sorted((root / directory).glob('????-??-??.csv')):
            try:
                stamp = date.fromisoformat(file.stem)
                table = pd.read_csv(file, dtype=str, encoding='utf-8-sig')
                if directory == 'bao':
                    updates = table['updateDate'].drop_duplicates()
                    if (len(updates) != 1 or not 0 <= (stamp - date.fromisoformat(updates.iloc[0])).days <= 365
                            or not table.industryClassification.eq('证监会行业分类').fillna(False).all()):
                        continue
                    table['code'] = table.code.str.replace('.', '', regex=False)
                    table['industry'] = table.industry.str.extract(r'^[A-S](\d\d)', expand=False)
                groups = table.set_index('code')['industry']
            except (KeyError, OSError, ValueError, TypeError, AttributeError):
                continue
            if not groups.index.is_unique or groups.index.hasnans:
                continue
            groups = groups[groups.str.fullmatch(r'\d\d', na=False)]
            if groups.empty:
                continue
            expires = str(stamp + timedelta(days=365))
            for day in calendar:
                if file.stem < day <= expires:
                    by_day[day][name] = groups
    return by_day


def disclosures(root, calendar):
    """巨潮预约披露表仅采实际日期。对照亦须已披露该期，不靠未来披露名单定义。"""
    by_day = defaultdict(dict)
    days = sorted(calendar)
    for file in sorted((root / 'cninfo').glob('????-??-??.json')):
        raw = read_json(file)
        try:
            period = date.fromisoformat(file.stem)
            rows = raw['prbookinfos']
            if (not isinstance(rows, list) or raw['totalRows'] != len(rows) or raw['hasNextPage'] is not False
                    or any(row['f001d_0102'] != file.stem for row in rows)):
                continue
            seen = set()
            releases = defaultdict(list)
            for row in rows:
                number, actual = row['seccode'], row['f006d_0102']
                code = ('sh' if number.startswith('6') else 'sz') + number
                if not board.is_main(code):
                    continue
                if code in seen:
                    raise ValueError('同一期有重复证券')
                seen.add(code)
                if not actual:
                    continue
                published = date.fromisoformat(actual)
                i = bisect_right(days, str(published))
                if period < published and i < len(days) and (date.fromisoformat(days[i]) - published).days <= 14:
                    releases[days[i]].append(code)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        previous = []
        kind = '年报' if file.stem.endswith('12-31') else '季报或半年报'
        for day, codes in sorted(releases.items()):
            signal = pd.Series(False, index=previous + codes)
            signal.loc[codes] = True
            by_day[day]['巨潮回补·' + kind + '新披露'] = signal
            previous.extend(codes)
    return by_day
