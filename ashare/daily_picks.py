"""AI 每日精选：盘后按收益打分从当晚四张名单里选 0 到 2 只，AI 写理由，事前封存，再按同一口径记账。

写明的例外，只限 `复盘/每日精选.html`。未经验证，不进名单排序、点评、竞价和盘中页，
也不产生 `scout_pipeline` 的正式推荐。
"""
from __future__ import annotations

import argparse
import hashlib
import json

import pandas as pd

from . import ai_relay, automation, bars, board, daily, exchange_calendar, paper, paths, pick_rank, review_receipts, track

LISTS = {'ladder': '连板', 'first': '首板', 'pullback': '回调', 'breakout': '突破'}
MIN_NIGHTS = 20
FIELDS = ('industry', 'boards', 'first_seal', 'breaks', 'seal_fund', 'pct', 'close', 'amount', 'turnover', 'net_main',
          'net_am', 'net_pm', 'since_zt', 'drawdown', 'vol_x', 'ma10_gap', 'reason', 'top_concept')
MARKET = ('mood', 'up', 'down', 'zt', 'zb', 'dt', 'zb_rate', 'top_boards', 'y_promote', 'y_zt_avg', 'amount', 'hot',
          'flow_source')
TEXTS = {'reason': '入选理由', 'counter': '反面证据', 'giveup': '次日放弃的情况'}
INSTRUCTION = (
    '你为沪深主板 1 至 3 天短线写选股说明。chosen 里的股票已由打分规则选定，不能增删、调换或另荐。'
    '规则只看历史收益排序，次日按开盘价买，开盘涨停买不进，第 2 天收盘卖。'
    'columns 是 candidates 各列名称，score 是规则预计收益，单位是百分点，只能用来比高低，不是承诺。'
    '只用给出的资料，不引用外部消息，不编造数字。null 表示没取到，不能当成 0。'
    '涨停本身不算风险。不写上涨概率，不承诺收益。'
    '返回对象：date 原日期，market 用一句中文写当天环境对短线的影响，picks 为数组，与 chosen 同样的股票和顺序，'
    '每项含 code 原代码、reason 这只票的看点、counter 反面证据、giveup 次日什么情况该放弃（三项各一句中文）。'
    'chosen 为空时 picks 返回空数组。')


def _file(day):
    return paths.DATA/'ai-runs'/day/'picks.json'


def _plain(value):
    if isinstance(value, str):
        return value
    if value is None or pd.isna(value):
        return None
    value = float(value)
    return int(value) if value.is_integer() else round(value, 4)


def packet(day):
    """只取当日已发布的收盘存档；同一只票出现在几张名单里时合成一行。"""
    if not automation._ready(day):
        raise ValueError(f'{day} 收盘资料未就绪')
    folder = paths.day_dir(day)
    if not (folder/'picks.csv').is_file():
        raise ValueError(f'{day} 四张名单未取到')
    # 同一只票可以在几张名单里，不能用要求代码唯一的 saved_table。
    picks = pd.read_csv(folder/'picks.csv', dtype={'code': str}, encoding='utf-8-sig')
    summary = automation._read(folder/'summary.json')
    rows, seen = [], {}
    for row in picks.to_dict('records'):
        code = row['code']
        if row['list'] not in LISTS or not board.is_main(code) or not board.tradable_name(row['name']):
            continue
        if code in seen:
            seen[code][2].append(LISTS[row['list']])
            continue
        seen[code] = [code, row['name'], [LISTS[row['list']]], *(_plain(row.get(k)) for k in FIELDS)]
        rows.append(seen[code])
    return dict(date=day, market={k: summary.get(k) for k in MARKET},
                columns=['code', 'name', 'lists', *FIELDS], candidates=rows)


def choose(data, special=()):
    """给候选逐只补预计收益，取达标的前几只。日线不全就报错，不凑数。"""
    scores, rule = pick_rank.score(data['date'], bars.load(), special), pick_rank.model()
    data['columns'].append('score')
    for row in data['candidates']:
        value = scores.get(row[0])
        row.append(None if value is None else round(value*100, 3))
    ranked = sorted((r for r in data['candidates'] if r[-1] is not None), key=lambda r: (-r[-1], r[0]))
    data['chosen'] = [r[0] for r in ranked if r[-1] > rule['threshold']*100][:rule['top']]
    return {k: rule[k] for k in ('version', 'threshold', 'top', 'exit', 'trained')}


def check(answer, data):
    """模型只写说明。股票和顺序必须与规则选出的一致，任何一项不合格就整份不收。"""
    if not isinstance(answer, dict) or answer.get('date') != data['date']:
        raise ValueError('AI 说明错日或格式不符')
    if not isinstance(answer.get('market'), str) or not answer['market'].strip():
        raise ValueError('AI 说明缺市场环境')
    picks = answer.get('picks')
    if not isinstance(picks, list) or [p.get('code') if isinstance(p, dict) else None for p in picks] != data['chosen']:
        raise ValueError('AI 说明的股票与规则选出的不一致')
    for pick in picks:
        if not all(isinstance(pick.get(k), str) and pick[k].strip() for k in TEXTS):
            raise ValueError(f"{pick['code']} 缺理由、反面证据或放弃条件")
    return dict(market=answer['market'].strip(), picks=[dict(code=p['code'], **{k: p[k].strip() for k in TEXTS}) for p in picks])


def _seal(body):
    text = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def _prospective(day, now):
    return (day == str(now.date()) and '15:00' <= now.strftime('%H:%M') < '21:38'
            and exchange_calendar.is_session(now.date()) is True)


def pick(day):
    """每个交易日只留第一份，资料后来重出也不重选。"""
    file = _file(day)
    if file.is_file():
        return '已有当日精选'
    if not _prospective(day, paper._now()):
        raise ValueError('只在交易日 15:00 至 21:38 前选当日的股票')
    data = packet(day)
    info = daily.load_info()
    rule = choose(data, set(info.code[[not board.tradable_name(n) for n in info.name]]))
    config = error = call = None
    answer = dict(market='', picks=[dict(code=code) for code in data['chosen']])
    if _relay_ready():
        try:
            from . import finance_packet
            data['finance'] = finance_packet.for_picks(day, data['chosen'], paper._now())
            config = ai_relay.settings()
            call = dict(model=config['model'], started_at=paper._now().isoformat())
            answer = check(review_receipts.ask_logged(INSTRUCTION, data, call), data)
        except Exception as e:  # 股票由规则定，AI 不通只缺说明，不能耽误封存
            error = f'{type(e).__name__}: {e}'[:200]
    now = paper._now()
    if not _prospective(day, now):
        raise ValueError('已过封存时间，不收')
    body = dict(at=now.isoformat(), rule=rule, config=config, ai_error=error, call=call,
                instruction=INSTRUCTION, packet=data, answer=answer)
    paper._write(file, dict(body, sha256=_seal(body)), exclusive=True)
    return ((f"已封存 {len(answer['picks'])} 只" if answer['picks'] else '已封存，今晚空仓')
            + (f'，AI 说明没拿到（{error}）' if error else ''))


def _relay_ready():
    return (paths.enabled('relay') and not (paths.HOME/'inference.json').is_file() and ai_relay.PROFILE.is_file()
            and ai_relay._key_file(ai_relay.settings()).is_file())


def scheduled(day):
    """收评之后调用。先出当天精选，再用已更新的名单跟踪重出页面。"""
    if not paths.enabled('ai_picks'):
        return '未启用'
    try:
        return pick(day)
    finally:
        write()


def load():
    """返回（通过核对的记录，原件有变的日期）。"""
    good, bad = [], []
    for file in sorted((paths.DATA/'ai-runs').glob('????-??-??/picks.json')):
        try:
            record = paper._read(file)
            seal = record.pop('sha256')
            if seal != _seal(record) or record['packet']['date'] != file.parent.name:
                raise ValueError
            good.append(record)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            bad.append(file.parent.name)
    return good, bad


def _result(row):
    """返回（状态，第 2 天收盘卖的收益）。没买算现金 0；停牌和缺行情不填 0。"""
    if row is None or pd.isna(row['buy']):
        return '待结算', None
    if pd.isna(row['gap']):
        return '停牌', None
    if row['buy'] == 0:
        return '开盘涨停，买不进', 0.0
    return ('待结算', None) if pd.isna(row['d2']) else ('已结算', float(row['d2']))


def settle(record, ledger):
    """一晚的逐只结果，以及和同晚全部候选平均的比较。"""
    codes = [r[0] for r in record['packet']['candidates']]
    day = ledger[ledger['date'] == record['packet']['date']].drop_duplicates('code').set_index('code')
    rows = []
    for item in record['answer']['picks']:
        row = day.loc[item['code']] if item['code'] in day.index else None
        state, value = _result(row)
        rows.append(dict(item, state=state, value=value, row=row))
    pool = day.reindex(codes)
    # 停牌和一直没有行情的不进对照，否则这一晚永远结算不了。
    pool = pool[~(pool['buy'].eq(0) & pool['gap'].isna()) & pool['exit'].ne('没有该日行情')]
    returns = pool['d2'].where(pool['buy'].ne(0), 0.0)
    values = [r['value'] for r in rows]
    done = bool(rows) and None not in values and len(returns) > 0 and bool(returns.notna().all())
    return dict(day=record['packet']['date'], rows=rows, done=done,
                mine=sum(values)/len(values) if done else None, pool=float(returns.mean()) if done else None)


def book():
    """页面要用的全部：记录、逐晚结算、原件不符的日期。"""
    records, bad = load()
    ledger = track.load_picks(paths.TRACK)
    for col in ('date', 'code', 'buy', 'gap', 'day1', 'd2', 'd3', 'rule', 'exit'):
        if col not in ledger:
            ledger[col] = pd.Series(dtype=object)
    return records, [settle(r, ledger) for r in records], bad


def write():
    from . import web_picks
    content = web_picks.page(*book(), pick_rank.model())
    target = paths.REPORTS/'每日精选.html'
    if (paths.PUSH_ENABLED and paths.SITE_KEY.is_file()
            and (not target.is_file() or target.read_text(encoding='utf-8') != content)):
        (paths.DATA/'online_repack.pending').touch()
    daily._write_text(content, target)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m ashare.daily_picks', description=__doc__)
    parser.add_argument('command', choices=['pick', 'page', 'packet'],
                        help='pick 选当日并出页，page 只重出页面，packet 只看将要发给模型的资料规模')
    parser.add_argument('day', nargs='?', default=str(paper._now().date()))
    args = parser.parse_args(argv)
    if args.command == 'packet':
        data = packet(args.day)
        print(f"{args.day} 候选 {len(data['candidates'])} 只，约 {len(json.dumps(data, ensure_ascii=False))} 字")
        return
    if args.command == 'pick':
        print(scheduled(args.day))
    write()
    print(paths.REPORTS/'每日精选.html')


if __name__ == '__main__':
    main()
