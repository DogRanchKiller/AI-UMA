"""仅研究的收盘指标实验。day 是可见资料截止日，root 只存实验副本。

固定最近 20 个相邻交易日对，先按当日指标分组，再观察下个交易日的涨跌幅。
不选参、不计算可成交收益、不写策略资格。passed 只表示隔离计算测试通过。
"""
import ast
from datetime import date, timedelta
from hashlib import sha256
import json
from math import isfinite
import operator
from pathlib import Path
import re
from statistics import fmean
import subprocess
import sys
from tempfile import TemporaryDirectory

from . import evo_market, exchange_calendar, paths, sources


FIELDS = {'pct': '当日涨跌幅（%）', 'turnover': '换手率（%）', 'vol_ratio': '量比（倍）',
          'amount': '成交额（元）', 'net_main': '个股净流入（元，东财主力或新浪净额，口径分列）',
          'volume': '成交量（手）', 'open': '开盘价（元）', 'close': '收盘价（元）',
          'high': '最高价（元）', 'low': '最低价（元）', 'preclose': '昨收参考价（元）'}
_OPS = {ast.Add: ('+', operator.add), ast.Sub: ('-', operator.sub),
        ast.Mult: ('*', operator.mul), ast.Div: ('/', operator.truediv),
        ast.UAdd: ('+', operator.pos), ast.USub: ('-', operator.neg)}


def _formula(proposal):
    if type(proposal) is not dict or set(proposal) != {'name', 'hypothesis', 'expression'}:
        raise ValueError('指标提案仅含 name、hypothesis、expression')
    for key, limit in [('name', 80), ('hypothesis', 500), ('expression', 160)]:
        text = proposal[key]
        if type(text) is not str or not text.strip() or len(text) > limit or not text.isprintable():
            raise ValueError(f'{key} 须为 1–{limit} 字的单行文本')
    expression = proposal['expression'].strip()
    if not re.fullmatch(r'[a-z0-9_. +*/()-]+', expression):
        raise ValueError('公式仅支持字段、数字、括号和加减乘除')
    try:
        tree = ast.parse(expression, mode='eval').body
    except SyntaxError as exc:
        raise ValueError('公式语法错误') from exc
    fields = set()

    # 只从白名单重建算式。原始文本（包括名称、假设）不会拼入可执行文件。
    def emit(node, depth):
        if depth > 8:
            raise ValueError('公式深度超过 8 层')
        if isinstance(node, ast.Name) and node.id in FIELDS:
            fields.add(node.id)
            return f'row[{node.id!r}]'
        if isinstance(node, ast.Constant) and type(node.value) in (int, float) and abs(node.value) <= 1e12:
            return repr(float(node.value))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return f'({_OPS[type(node.op)][0]}{emit(node.operand, depth+1)})'
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return f'({emit(node.left, depth+1)} {_OPS[type(node.op)][0]} {emit(node.right, depth+1)})'
        raise ValueError('公式含未授权字段、语法或绝对值超过 1e12 的常数')

    if sum(1 for _ in ast.walk(tree)) > 64:
        raise ValueError('公式超过 64 个语法节点')
    code = emit(tree, 1)
    if not fields:
        raise ValueError('公式至少引用一个行情字段')
    return tree, sorted(fields), code


def _program(tree, fields, code):
    # 测试期望值用树遍历独立计算，候选则执行重建的浮点算式。
    def reference(node, row):
        if isinstance(node, ast.Constant):
            return float(node.value)
        if isinstance(node, ast.Name):
            return row[node.id]
        fn = _OPS[type(node.op)][1]
        if isinstance(node, ast.UnaryOp):
            return fn(reference(node.operand, row))
        return fn(reference(node.left, row), reference(node.right, row))

    cases = []
    for seed in (1.25, -2.5, 0.0, 7.0):
        row = {key: seed * (i if seed != 7 else i*i+1) for i, key in enumerate(fields, 1)}
        try:
            value = reference(tree, row)
        except ArithmeticError:
            value = None
        cases.append((row, value if value is not None and isfinite(value) else None))
    cases.extend(({**cases[0][0], key: None}, None) for key in fields)
    candidate = f'''from math import isfinite


def score(row):
    try:
        value = {code}
        return value if isfinite(value) else None
    except (ArithmeticError, KeyError, TypeError):
        return None
'''
    tests = f'''
import json
import sys

cases = {cases!r}
for row, expected in cases:
    assert score(row) == expected
assert any(expected is not None for _, expected in cases)
json.dump([score(row) for row in json.load(sys.stdin)], sys.stdout, allow_nan=False)
'''
    return candidate, tests


def _snapshot(day, fields):
    summary = evo_market._summary(day)
    if '快照只取到' in str(summary.get('source')):
        return None
    rows = evo_market._market(day, summary)
    if rows is None:
        return None
    flow = None
    if 'net_main' in fields:
        try:
            kind = sources.source_kind(sources.saved_source(paths.DAILY / day, rows))
            flow = sources.FLOW_NAMES.get(kind)
        except OSError:
            pass
        if flow != (summary.get('flow_source') or '东财'):
            flow = None

    def number(row, key):
        try:
            value = float(row[key])
        except (KeyError, ValueError, TypeError):
            return None
        if not isfinite(value):
            return None
        if key == 'net_main':
            amount = number(row, 'amount')
            if not flow or not amount or abs(value) > amount:
                return None
        elif key != 'pct' and value < 0:
            return None
        return value

    quotes = rows.reindex(columns=sorted(set(fields) | {'amount', 'pct'})).to_dict('index')
    return dict(flow=flow, pct={c: float(r['pct']) for c, r in quotes.items()},
                inputs=[{k: number(r, k) for k in fields} for r in quotes.values()])


def _compare(day, target, snap, later, scores):
    record = dict(day=day, target=target, flow=snap['flow'] if snap else None, spread_pp=None)
    if not snap:
        return dict(record, gap='当日收盘缺档或待核')
    ranked = sorted((v, c) for c, v in zip(snap['pct'], scores, strict=True) if v is not None)
    record.update(scored=len(ranked), unscored=len(scores) - len(ranked))
    if len(ranked) < 2:
        return dict(record, gap='有效分数不足')
    size = max(1, len(ranked) // 5)
    low, high = ranked[size-1][0], ranked[-size][0]
    if high == low:
        return dict(record, gap='分界同分，无法分组')
    following = later['pct'] if later else {}
    for key, codes in [('high', [c for v, c in ranked if v >= high]),
                       ('low', [c for v, c in ranked if v <= low])]:
        paired = {c: following[c] for c in codes if c in following}
        losses = [c for c, v in paired.items() if v < 0]
        record[key] = dict(total=len(codes), matched=len(paired), missing=len(codes)-len(paired),
                           mean_pct=fmean(paired.values()) if paired else None,
                           down=len(losses), up=sum(v > 0 for v in paired.values()),
                           worst=min(losses, key=paired.get) if losses else None)
    if all(record[k]['matched'] for k in ('high', 'low')):
        record['spread_pp'] = record['high']['mean_pct'] - record['low']['mean_pct']
    else:
        record['gap'] = '次日收盘缺档或分组无法配对'
    return record


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))


def experiment(proposal: dict, day: str, root: Path) -> dict:
    """提案或截止日非法抛 ValueError。source 相对 root，结果和运行失败均按内容单独存档。"""
    tree, fields, code = _formula(proposal)
    if type(day) is not str or str(date.fromisoformat(day)) != day:
        raise ValueError('截止日须为 YYYY-MM-DD')
    end = date.fromisoformat(day)
    start = end - timedelta(days=min(60, end.toordinal()-1))
    days = ([str(d) for d in exchange_calendar.confirmed_sessions(start, end)][-21:]
            if end.year in exchange_calendar.HOLIDAYS else [])
    snapshots = [_snapshot(d, fields) for d in days]
    inputs = [row for snap in snapshots[:-1] if snap for row in snap['inputs']]
    candidate, tests = _program(tree, fields, code)
    base = root / 'lab' / day
    base.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=base) as tmp:
        folder = Path(tmp) / 'run'
        folder.mkdir()
        # -I -S 排除工作目录、用户包和启动钩子。只执行此次生成的文件，绝不载入存档代码。
        script = candidate + tests
        (folder / 'run.py').write_text(script, encoding='utf-8', newline='\n')
        error = ''
        comparisons = []
        try:
            proc = subprocess.run([sys.executable, '-I', '-S', '-B', 'run.py'], cwd=folder,
                                  input=_json(inputs).encode(), capture_output=True, check=True, timeout=8)
            values = json.loads(proc.stdout)
        except subprocess.TimeoutExpired:
            error = '隔离计算超时'
        except (subprocess.CalledProcessError, OSError, ValueError):
            error = '隔离计算或测试失败'
        else:
            offset = 0
            for i, d in enumerate(days[:-1]):
                snap = snapshots[i]
                stop = offset + (len(snap['inputs']) if snap else 0)
                comparisons.append(_compare(d, days[i+1], snap, snapshots[i+1], values[offset:stop]))
                offset = stop

        spreads = [r['spread_pp'] for r in comparisons if r['spread_pp'] is not None]
        failed = sum(v <= 0 for v in spreads)
        detail = error or (f'计算测试通过，最近 {len(comparisons)} 对交易日可比 {len(spreads)} 对，'
                           f'高分组次日平均涨跌幅未超低分组 {failed} 对，缺档或不可比 {len(comparisons)-len(spreads)} 对。')
        detail += '仅研究，历史对照可能过拟合，未核成交与费用，不能晋级。'
        result = dict(title=proposal['name'], detail=detail, passed=not error, day=day,
                      research_only=True, promotable=False, compared=len(spreads), failed=failed,
                      comparisons=comparisons, error=error)
        manifest = dict(proposal=proposal, fields={k: FIELDS[k] for k in fields},
                        method='当日两端各取五分之一（向下取整，至少一只，包含同分），按次日可配对个股等权比较。',
                        days=days, data_sha256=sha256(_json(snapshots).encode()).hexdigest(),
                        script_sha256=sha256(script.encode()).hexdigest())
        key = sha256(_json([manifest, result]).encode()).hexdigest()
        dest = base / key
        result['source'] = (dest / 'result.json').relative_to(root).as_posix()
        for name, value in [('manifest.json', manifest), ('result.json', result)]:
            (folder / name).write_bytes(_json(value).encode())
        if dest.exists():
            for file in folder.iterdir():
                if file.read_bytes() != (dest / file.name).read_bytes():
                    raise ValueError('已有实验存档内容不符，未覆盖')
        else:
            folder.rename(dest)
    return result
