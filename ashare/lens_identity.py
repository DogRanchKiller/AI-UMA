"""python -m ashare.lens_identity YYYY-MM-DD。只读本机历史资料，写按日研究摘要。"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

import pandas as pd

from . import board, paths
from .lab import archives, sample
from .lab.__main__ import version as model_version


VERSION = 1


def _table(title, columns, rows, note):
    return dict(title=title, columns=columns, rows=rows, note=note)


def _pool_names(root, through):
    parts = []
    for file in sorted(root.glob('????-??-??.csv')):
        if file.stem > through:
            continue
        table = pd.read_csv(file, usecols=['code', 'name', 'pct']).dropna()
        if table.code.duplicated().any():
            raise ValueError(f'{file.name} 的涨停池代码重复')
        parts.append(table.assign(date=file.stem))
    if not parts:
        return pd.DataFrame(columns=['date', 'code', 'name', 'pct'])
    return pd.concat(parts, ignore_index=True)


def _compare(panel, names):
    # 仅同日同股且涨幅吻合才用补查的简称。池子只覆盖涨停子群，不能据其余行缺席推断 ST。
    p = panel.merge(names, how='left', on=['date', 'code'], validate='one_to_one')
    matched = p.name.notna() & (p.pct - p.r1).abs().le(.05)
    accepted = matched & p.name.fillna('').map(board.tradable_name)
    after = (p.identity_known | accepted) & ~(matched & ~accepted)
    masks = [p.identity_known, after]
    paired = set.intersection(*(set(p.loc[m & p.y5.notna(), 'date']) for m in masks))
    rows = []
    for name, mask in zip(('原有逐日身份', '补核同日涨停池简称后'), masks):
        values = p.loc[mask & p.date.isin(paired)].groupby('date').y5.agg(['count', 'mean'])
        pct = f"{values['mean'].mean():+.3f}%" if paired else '—'
        rows.append([name, int(mask.sum()), int((~mask).sum()), len(paired), int(values['count'].sum()), pct])
    return _table('已知身份子样本补核前后', ['样本', '可纳入股日', '其余股日', '共同结果日数（按信号日）',
                  '共同日可结算股次', '五日净均'], rows,
                  f'原研究面板 {len(p):,} 股日。同股同日匹配并通过涨幅差不超过 0.05 个百分点的有 {matched.sum():,} 股日，'
                  f'另有 {(p.name.notna() & ~matched).sum():,} 股日涨幅不符。两组均使用原五日成交标签，'
                  '逐日等权且采用相同信号日。新增样本集中在涨停股，均值变化受选样影响。'), matched, p


def _quarter_names(file, expected, codes):
    # 季表简称只证明报告期截面的状态，不将发布日当成更名生效日。
    exe = shutil.which('pdftotext')
    if not exe:
        git_tool = Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Git/mingw64/bin/pdftotext.exe'
        if not git_tool.is_file():
            return None
        exe = str(git_tool)
    if hashlib.sha256(file.read_bytes()).hexdigest() != expected:
        raise ValueError(f'{file.name} 与来源索引指纹不符')
    text = subprocess.check_output([exe, '-raw', '-enc', 'UTF-8', str(file), '-']).decode('utf-8')
    names = {}
    for number, raw in re.findall(r'(?m)(?<!\d)(\d{6})[ \t]+([^\r\n\f]+)', text):
        code = ('sh' if number.startswith('6') else 'sz') + number
        if code in codes:
            if code in names:
                raise ValueError(f'{file.name} 有重复代码')
            names[code] = board.clean_name(raw)
    if names.keys() != codes:
        raise ValueError(f'{file.name} 简称与季表成分对不上')
    return names


def _membership(root, day, bars):
    codes = set(bars.code)
    rows = []
    missing, exit_names = set(), {}
    for entry in sorted(json.loads((root / 'index.json').read_text(encoding='utf-8')), key=lambda r: r['day']):
        stamp = entry['day']
        if stamp > day:
            continue
        table = pd.read_csv(root / f'{stamp}.csv', dtype=str)
        members = {c for c in table.code if board.is_main(c)}
        absent = members - codes
        missing.update(absent)
        names = _quarter_names(root / f'{stamp}.pdf', entry['sha256'], members)
        st = retired = '—'
        if names is not None:
            st = sum('ST' in n.upper() for n in names.values())
            exiting = {c: n for c, n in names.items() if '退' in n}
            exit_names.update({c: n for c, n in exiting.items() if c in absent})
            retired = len(exiting)
        rows.append([stamp, len(members), len(absent), st, retired])
    examples = '、'.join(f'{n}（{c}）' for c, n in sorted(exit_names.items())) or '无已核实例'
    return _table('历史上市名册与遗漏证券', ['季表发布日期', '主板代码', '整段有效日线缺席', '季表简称含ST', '简称含退'], rows,
                  f'证监会季表与本次日线去重比对，{len(missing)} 个历史代码整段缺席，其中简称含退的有 {len(exit_names)} 个：{examples}。'
                  '季表反映该季度，缺逐日更名、风险警示生效日及完整摘牌日期。缺席还可能来自采集遗漏，缺日线无法重算收益。')


def _industry(root, panel, calendar):
    archives_by_day = archives.industries(root, calendar)
    covered = {'证监会季表': 0, 'BaoStock历史行业': 0}
    any_source = agree = conflict = 0
    for day, group in panel.groupby('date', sort=False):
        sources = archives_by_day.get(day, {})
        if not sources:
            continue
        labels = pd.DataFrame({key: group.code.map(s) for key, s in sources.items()})
        for key in labels:
            covered[key] += int(labels[key].notna().sum())
        any_source += int(labels.notna().any(axis=1).sum())
        if len(labels.columns) == 2:
            both = labels.dropna()
            same = int(both.iloc[:, 0].eq(both.iloc[:, 1]).sum())
            agree += same
            conflict += len(both) - same
    return _table('历史行业覆盖', ['截面来源或核对项', '研究股日'], [[k, v] for k, v in covered.items()] + [
        ['至少一个来源', any_source], ['两源同类', agree], ['两源不同类', conflict], ['两源均缺', len(panel)-any_source]],
        '按已有行业研究口径，发布或查询截面的次日起最多沿用 365 天。两源分别更新，分类均取证监会两位大类。'
        '截面之间的具体变更日期未知。行业表中的简称未用于补历史逐日身份。')


def audit(day):
    ctx = sample.load(paths.DATA, through=day)
    if ctx['day'] != day:
        raise ValueError(f'要求截止 {day}，实际可用研究日 {ctx["day"]}')
    p = ctx['panel'][['date', 'code', 'identity_known', 'r1', 'y5', 'is_limit']]
    identity, matched, joined = _compare(p, _pool_names(paths.DATA / 'themes', day))
    flags = sample.history.st_flags(paths.DATA, ctx['bars'])
    flags = flags.loc[flags.index.get_level_values('date').isin(ctx['calendar'])]
    limits = joined.loc[matched, 'is_limit']
    limit_table = _table('逐日身份及涨停核对', ['核对项', '数量'], [
        ['已有明确逐日 ST 标记（含正常）', len(flags)], ['其中标为 ST', int(flags.eq(1).sum())],
        ['同日市场简称快照交易日', len(ctx['verified'])], ['可比的历史涨停池股日', len(limits)],
        ['其中原研究按普通主板上限识别为涨停', int(limits.sum())], ['两者不一致', int((~limits).sum())]],
        '逐日标记来自 BaoStock；样本已排除原有已知不合格身份。涨停池只记录封板股票。'
        '无完整逐证券每日上下限价、IPO/复牌例外及交易所规则生效表，不能从偏差倒推制度变动日期或修正全部成交。')
    source = paths.DATA / 'research' / 'model-lab' / 'sources'
    return dict(version=VERSION, model=model_version(), day=day, rows=len(p), before=int(p.identity_known.sum()),
                tables=[identity, limit_table, _membership(source / 'csrc', day, ctx['bars']),
                        _industry(source, p, ctx['calendar'])])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('day', type=date.fromisoformat)
    day = parser.parse_args().day.isoformat()
    result = audit(day)
    path = paths.DATA / 'research' / 'lens-identity' / f'{day}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix='.tmp', delete=False, mode='w', encoding='utf-8') as file:
        tmp = Path(file.name)
    try:
        tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    print(path, result['tables'][0]['rows'])


if __name__ == '__main__':
    main()
