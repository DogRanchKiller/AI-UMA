"""市场资格。evaluate 只读。python -X utf8 -m ashare.scout_eligibility：

strategy 文件.json  逐策略追加凭证。id 为小写英文数字和连字符，name、revision、group、
status（active/limited/paused/retired）、reason 必填。active 还需 owner、expires（含时区）、
criteria、history/holdout/forward（各含 start、end、n、passed、report）、stress 和 review
（各含 passed、report，review 另含 reviewer）。统一版 revision 是进化版本，criteria 和 report
必须是登记标准与对应原件的摘要，详见 docs/模块.md。样本期按日先后不重叠。
prepare 日 版本 代码 id  取最新凭证、双回执、目标日盘口摘要，输出待填写的整批计划 JSON。
plan 文件.json  填好并合并同版本各股 plans 后整批追加，空 plans 撤回。以最新一批为准。
rank 为综合顺位，price/stop 为分，fee 为含滑点每手总费用分，until 为带时区截止。
fit、why 写当前适用依据、横向比较。risk 为本次风险复核，add_review 留空或另填同格式。
check 日 版本  重读当前资格。摘要核对本机原件，无法证明外部报告的真实性或未来成交。
"""
import argparse
import json
import math
import re
from hashlib import sha256
from unicodedata import normalize
from datetime import date, datetime, time, timedelta
from pathlib import Path

from . import board, evo_governance, paths
from .evo_store import BJ

BAD = (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError, RecursionError)


class _Blocked(ValueError):
    pass


def _require(ok, reason):
    if not ok:
        raise _Blocked(reason)


def _require_research():
    _require(paths.research_jobs(), '当前实例未获研究授权')


def _original(row):
    """补写记录只供查阅，不能成为正式资格的依据。"""
    _require(not any(row.get(k) for k in ('auto', 'autofill', 'backfill', 'backfilled', 'reconstructed', 'replay'))
             and row.get('mode', 'seal') == 'seal'
             and row.get('source') not in ('自动补写', '历史重演', 'auto', 'backfill', 'replay'),
             '自动补写或重演记录不具备市场资格')


def _text(row, *keys):
    return all(isinstance(row.get(k), str) and row[k].strip() for k in keys)


def _time(value):
    at = datetime.fromisoformat(value)
    _require(at.tzinfo is not None, '时间缺时区')
    return at.astimezone(BJ)


def _unique(pairs):
    row = dict(pairs)
    _require(len(row) == len(pairs), '存在重复字段或代码')
    return row


def _latest(folder, kind, now, *, replay=False):
    latest = None
    seen = set()
    for file in folder.glob('*.json'):
        raw = file.read_bytes()
        record = json.loads(raw, object_pairs_hook=_unique)
        at = _time(record['at'])
        if replay and at > now:
            continue
        _require(file.stem == sha256(raw).hexdigest() and record['schema'] == 1 and at <= now,
                 f'{kind}摘要、格式或时点待核')
        _require(at not in seen, f'{kind}同一时点记录冲突')
        seen.add(at)
        if latest is None or at > latest[0]:
            latest = at, file.stem, record
    _require(latest, f'缺本机{kind}')
    at, digest, record = latest
    _original(record)
    _original(record['payload'])
    return at, digest, record['payload']


def _strategy_dir(key):
    _require(re.fullmatch('[a-z0-9][a-z0-9-]*', key), '策略编号无效')
    return paths.DATA / 'scout-eligibility' / 'strategies' / key


def _plan_dir(data):
    return paths.DATA / 'scout-eligibility' / 'plans' / data['day'] / data['version']


def _validate_strategy(s, at, *, data=None, as_of=None):
    _require(_text(s, 'name', 'revision', 'group', 'reason') and
             s['status'] in ('active', 'paused', 'limited', 'retired'), '策略信息或状态待核')
    if s['status'] != 'active':
        return
    _require(_text(s, 'owner', 'criteria') and at < _time(s['expires']), '缺事前标准、负责人或凭证已过期')
    gates = evo_governance.criteria()
    end = date.min
    for field, title in [('history', '历史验证'), ('holdout', '独立样本'), ('forward', '前向模拟'),
                         ('stress', '压力测试'), ('review', '独立审核')]:
        step = s.get(field)
        _require(isinstance(step, dict) and step.get('passed') is True and _text(step, 'report'),
                 f'{title}缺报告或未通过')
        if field in ('history', 'holdout', 'forward'):
            start, finish = date.fromisoformat(step['start']), date.fromisoformat(step['end'])
            _require(end < start <= finish < at.date() and type(step['n']) is int and step['n'] >= gates[field+'_n'],
                     f'{title}样本数、日期或独立性待核')
            end = finish
    _require(_text(s['review'], 'reviewer') and
             normalize('NFKC', s['review']['reviewer']).strip().casefold() !=
             normalize('NFKC', s['owner']).strip().casefold(), '策略审核不独立')
    if data is not None or (paths.DATA.parent/'unified_enabled').is_file() or (paths.HOME/'unified_enabled').is_file():
        from . import strategy_admission
        strategy_admission.verify(s, at, data if data is not None else paths.DATA, as_of=as_of)


def _receipts(data, result, code):
    from . import scout_archive as store
    packet = store.packet(data, code)
    _require(not packet['gaps'], '、'.join(packet['gaps']))
    state = result['states'].get(code, {})
    history = state.get('history', [])
    _require(not any(r['status'] == '已返回' and r['answer']['verdict'] != '继续研究' for r in history),
             '研究或反方仍有存疑、否决')
    refs, models = {}, set()
    for role, name in [('study', '研究'), ('review', '反方')]:
        runs = sorted((r for r in history if r['role'] == role), key=lambda r: _time(r['ended']))
        _require(runs, f'缺真实{name}回执')
        last = runs[-1]
        _original(last)
        _require(last['status'] == '已返回', f'最新{name}失败或过时')
        _require(all(_time(r['ended']) < _time(last['ended']) and _time(r['started']) <= _time(last['started'])
                     for r in runs[:-1]), f'{name}回执时序冲突')
        # results 已核对原始文件和时段。绑定具体两份原件，不能沿用旧的独立组合。
        digest = store._digest(store._encode(last))
        file = paths.DATA / 'scout' / data['day'] / data['version'] / f'event-{digest}.json'
        _require(file.is_file() and last['packet'] == packet and store._valid(last['answer'], packet),
                 f'{name}回执与封存不符')
        refs[role] = digest
        models.add(last['model'].strip().casefold())
    _require(len(models) == 2 and '' not in models, '最新研究与反方模型不独立')
    _require(not state['reasons'], '、'.join(state['reasons']))
    return refs


def _bindings(data, result, code, key, until, now, *, replay=False):
    at, digest, strategy = _latest(_strategy_dir(key), '策略准入凭证', now, replay=replay)
    _validate_strategy(strategy, at)
    _require(strategy['id'] == key and strategy['status'] == 'active', '策略未开放、受限或已暂停')
    _require(at <= _time(data['at']) and until <= _time(strategy['expires']), '策略凭证未覆盖封存至计划截止')
    stock = data['scan']['universe'][code]
    _require(board.is_main(code) and board.tradable_name(stock['name']) and strategy['group'] in stock['groups'],
             '不在该策略适用的主板候选组')
    return dict(id=key, strategy=strategy['name'] + ' ' + strategy['revision'], certificate=digest,
                **_receipts(data, result, code))


def _quote(data, code, slot, now):
    hm = slot.strftime('%H:%M')
    file = paths.DATA / 'minute' / data['target'] / 'slots' / f'{slot:%H%M}.json'
    _require(file.is_file(), f'{hm} 分钟行情缺档')
    raw = file.read_bytes()
    snap = json.loads(raw, object_pairs_hook=_unique)
    row = snap['rows'].get(code)
    stock = data['scan']['universe'][code]
    _require(snap['day'] == data['target'] and snap['minute'] == hm and snap['source'] == '腾讯' and row
             and row['issues'] == [] and not row.get('error') and row['name'] == board.clean_name(stock['name']),
             f'{hm} 行情缺失、异常或与封存冲突')
    _original(snap)
    _original(row)
    quoted = datetime.strptime(row['quote_at'], '%Y%m%d%H%M%S').replace(tzinfo=BJ)
    received = _time(row['collected_at'])
    _require(slot <= quoted <= received <= now and received < slot + timedelta(minutes=1), f'{hm} 报价时点不符')
    for k in ('volume', 'amount', 'ask_volume', 'preclose', 'price', 'ask', 'limit_up'):
        n = row.get(k)
        _require(type(n) in (int, float) and 0 < n < math.inf, f'{hm} 价量或卖一待核')
    close = stock['close']
    _require(row['preclose'] == close and row['limit_up'] == board.limit_up(close), f'{hm} 昨收或涨停价不符')
    low = board.limit_down(close)
    _require(row['ask_volume'] >= 1 and all(low <= row[k] <= row['limit_up'] and
             round(row[k], 2) == row[k] for k in ('price', 'ask')), f'{hm} 价格越界或卖一不足一手')
    return sha256(raw).hexdigest(), round(row['ask'] * 100), round(row['price'] * 100)


def _window(now):
    if time(9, 30) <= now.time() < time(11, 30):
        return now.replace(hour=11, minute=30, second=0, microsecond=0)
    _require(time(13) <= now.time() < time(14, 57), '当前不在连续竞价时段')
    return now.replace(hour=14, minute=57, second=0, microsecond=0)


def _latest_slot(data, now):
    slot = now.replace(second=0, microsecond=0)
    if not (paths.DATA / 'minute' / data['target'] / 'slots' / f'{slot:%H%M}.json').is_file():
        slot -= timedelta(minutes=1)
    _window(slot)
    return slot


def _marks(data, slot, now):
    """仅为浏览器只读账本提供同分钟估值，不读取本人持仓。"""
    file = paths.DATA / 'minute' / data['target'] / 'slots' / f'{slot:%H%M}.json'
    snap = json.loads(file.read_bytes(), object_pairs_hook=_unique)
    _require(snap['day'] == data['target'] and snap['minute'] == slot.strftime('%H:%M')
             and snap['source'] == '腾讯', '估值时点或来源不符')
    _original(snap)
    prices = {}
    for code, row in snap['rows'].items():
        try:
            _original(row)
            price = row['price']
            quoted = datetime.strptime(row['quote_at'], '%Y%m%d%H%M%S').replace(tzinfo=BJ)
            received = _time(row['collected_at'])
            if (board.is_main(code) and row['issues'] == [] and not row.get('error')
                    and slot <= quoted <= received <= now and received < slot + timedelta(minutes=1)
                    and type(price) in (float, int) and 0 < price < math.inf and round(price, 2) == price):
                prices[code] = round(price * 100)
        except BAD:
            continue
    return prices


def _fields(p, at):
    until = _time(p['until'])
    minutes = int((until - at).total_seconds() // 60)
    _require(until <= _window(at) and minutes >= 1, '窗口不足一分钟或跨交易时段')
    _require(all(type(p[k]) is int and 0 < p[k] <= 2**53 - 1 for k in ('price', 'stop', 'rank'))
             and p['stop'] < p['price'] and type(p['fee']) is int and 0 <= p['fee'] <= 2**53 - 1
             and type(p['monitor']) is bool and _text(p, 'strategy', 'fit', 'why'), '价格、保护价、费用、排序或比较依据不完整')
    return dict(reasons=[], minutes=minutes, add=False, until=until.isoformat(),
                **{k: p[k] for k in ('strategy', 'price', 'stop', 'rank', 'fee', 'monitor', 'why')})


def _verify(data, result, code, p, at, now, *, replay=False):
    _original(p)
    until = _time(p['until'])
    _require(at <= now < until, '市场计划已过期')
    refs = _bindings(data, result, code, p['id'], until, now, replay=replay)
    _require(all(p.get(k) == v for k, v in refs.items()), '策略版本或最新研究回执与计划不符')
    for k, title in [('risk', '风险'), ('add_review', '加仓')]:
        if k == 'add_review' and p.get(k) is None:
            continue
        check = p.get(k)
        _require(isinstance(check, dict) and check.get('passed') is True and _text(check, 'reviewer', 'basis'),
                 f'{title}未复核通过')
        _original(check)
    _require(p.get('add_review') != p['risk'], '加仓须另做复核')
    slot = first = _time(p['minute'])
    _require(slot.second == slot.microsecond == 0 and slot <= at and slot.date() == at.date()
             and _window(slot) == _window(at), '绑定行情时间不符')
    last = _latest_slot(data, now)
    _require(first <= last, '缺绑定分钟行情')
    while slot <= last:
        digest, ask, price = _quote(data, code, slot, at if slot == first else now)
        _require(slot != first or digest == p['quote'], '绑定分钟原件有变动')
        _require(ask == p['price'] and price > p['stop'], f'{slot:%H:%M} 卖一已变或触及保护价')
        slot += timedelta(minutes=1)


def _batch_fields(rows, at):
    plans = {code: _fields(p, at) for code, p in rows.items()}
    _require(len({p['rank'] for p in plans.values()}) == len(rows), '综合顺位冲突')
    return plans


def _eligible(data, result, through, now):
    _require(data['mode'] == 'seal', '历史重演或程序初筛不具备市场资格')
    _original(data)
    _require(not data['changed'] and not result['invalid'], '原始资料或回执变动，待核')
    _require(through == now.date() and data['target'] == str(through), '仅在封存对应的下一交易日核验市场资格')


def evaluate(data, result, through):
    """只接受 scout_archive.load 和 results 的原始结果。仅 reasons 为空的计划可参评。"""
    from . import scout_archive as store
    now = store._now()
    try:
        _require_research()
        _eligible(data, result, through, now)
        at, _, batch = _latest(_plan_dir(data), '市场计划及策略准入依据', now)
        _require(all(batch[k] == data[k] for k in ('day', 'target', 'version')) and at.date() == through,
                 '计划日期或封存版本不符')
        rows = batch['plans']
        _require(rows and isinstance(rows, dict), '本批市场计划已撤回')
        plans = _batch_fields(rows, at)
    except BAD as exc:
        return dict(reasons=[str(exc) if isinstance(exc, _Blocked) else '市场计划原件无法核实'], plans={})
    for code, p in rows.items():
        try:
            _verify(data, result, code, p, at, now)
            plans[code]['add'] = p.get('add_review') is not None
        except BAD as exc:
            plans[code]['reasons'].append(str(exc) if isinstance(exc, _Blocked) else '个股计划、凭证或行情资料不完整')
    try:
        slot = _latest_slot(data, now)
        prices = _marks(data, slot, now)
    except BAD:
        return dict(reasons=['最新分钟行情待核'], plans=plans)
    return dict(reasons=[], plans=plans, accountDay=data['target'], prices=prices, checked=now.isoformat(),
                minute=slot.isoformat(), refresh=(slot + timedelta(minutes=2)).isoformat())


def prepare(day, version, code, key):
    from . import scout_archive as store
    _require_research()
    data = store.load(day, version)
    now = store._now()
    result = store.results(data, now.date())
    _eligible(data, result, now.date(), now)
    _window(now)
    refs = _bindings(data, result, code, key, now, now)
    slot = _latest_slot(data, now)
    digest, ask, _ = _quote(data, code, slot, now)
    plan = dict(**refs, minute=slot.isoformat(), quote=digest, price=ask, stop=None, fee=None, rank=None,
                until='', monitor=None, why='', fit='', risk=dict(passed=None, reviewer='', basis=''), add_review=None)
    return dict(day=day, target=data['target'], version=version, plans={code: plan})


def record(kind, payload):
    """手动录入，不接受自填的录入时点。只追加，不覆盖历史版本。"""
    from . import scout_archive as store
    _require_research()
    _original(payload)
    now = store._now()
    if kind == 'strategy':
        folder = _strategy_dir(payload['id'])
        _validate_strategy(payload, now)
    else:
        _require(kind == 'plan' and isinstance(payload['plans'], dict), '计划格式不符')
        data = store.load(payload['day'], payload['version'])
        result = store.results(data, now.date())
        _eligible(data, result, now.date(), now)
        _require(payload['target'] == data['target'], '计划交易日不符')
        _batch_fields(payload['plans'], now)
        for code, row in payload['plans'].items():
            _verify(data, result, code, row, now, now)
        folder = _plan_dir(data)
    raw = store._encode(dict(schema=1, at=now.isoformat(), payload=payload))
    digest = store._digest(raw)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f'{digest}.json').open('xb') as file:
        file.write(raw)
    return digest


if __name__ == '__main__':
    from . import scout_archive as store
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    actions = parser.add_subparsers(dest='kind', required=True)
    for kind in ('strategy', 'plan'):
        actions.add_parser(kind).add_argument('file', type=Path)
    for kind in ('check', 'prepare'):
        cmd = actions.add_parser(kind)
        cmd.add_argument('day')
        cmd.add_argument('version')
        if kind == 'prepare':
            cmd.add_argument('code')
            cmd.add_argument('id')
    args = parser.parse_args()
    try:
        _require_research()
        if args.kind in ('strategy', 'plan'):
            print(record(args.kind, json.loads(args.file.read_bytes(), object_pairs_hook=_unique)))
        elif args.kind == 'prepare':
            print(json.dumps(prepare(args.day, args.version, args.code, args.id), ensure_ascii=False, indent=2))
        else:
            data = store.load(args.day, args.version)
            today = store._now().date()
            print(json.dumps(evaluate(data, store.results(data, today), today), ensure_ascii=False))
    except BAD as exc:
        parser.error(str(exc))
