"""以已核对的盘后原件单独重建复盘。只在内存续接日线，不写正式名单或历史成绩。"""
import argparse
import hashlib
import json
from datetime import date, datetime, timedelta

import pandas as pd

from . import bars, board, daily, exchange_calendar, paths, recap, report, sources, themes, trend, web


def snapshot(day):
    folder = paths.DATA / 'supplement-close' / f'{day}-sources'
    source = json.loads((folder / 'provenance.json').read_bytes())
    file = folder / 'market.candidate.csv'
    if (source['trade_date'] != day or source['quote_time_range'][0] < day.replace('-', '') + '150000'
            or hashlib.sha256(file.read_bytes()).hexdigest() != source['sha256'][file.name]):
        raise ValueError('收盘原件日期、时间或摘要不符')
    snap = pd.read_csv(file)
    if (len(snap) != source['valid'] or snap.code.duplicated().any() or not snap.trade_date.eq(day).all()
            or not snap.code.map(board.is_main).all() or not snap.name.notna().all()):
        raise ValueError('收盘样本覆盖、交易日或代码待核')
    checks = json.loads((folder / 'checks.json').read_bytes())
    for name in ('indices.json', 'flow/ths_zt.csv', 'flow/em_zb.csv', 'flow/ths_dt.csv', 'flow/sina_flow.csv'):
        if checks['day'] != day or hashlib.sha256((folder/name).read_bytes()).hexdigest() != checks['sha256'][name]:
            raise ValueError(f'{name} 日期或摘要不符')
    pools = {k: pd.read_csv(folder / 'flow' / name) for k, name in
             [('zt', 'ths_zt.csv'), ('zb', 'em_zb.csv'), ('dt', 'ths_dt.csv')]}
    prices = snap.set_index('code').close
    for pool in pools.values():
        if pool.code.duplicated().any() or not pool.code.map(prices).eq(pool.close).all():
            raise ValueError('池子代码或价格与行情不符')
    raw = folder / 'flow' / 'raw'
    receipts = json.loads((raw / 'ths_project_receipt.json').read_bytes())
    receipt, = (r for r in receipts if r['kind'] == 'zt')
    content = (raw / 'ths_project_zt.json').read_bytes()
    data = json.loads(content)['data']
    reasons = {themes._code(r['code'], r['market_id']): r.get('reason_type') or '' for r in data['info']}
    if (hashlib.sha256(content).hexdigest() != receipt['sha256'] or str(data['date']) != day.replace('-', '')
            or set(reasons) != set(pools['zt'].code) or len(reasons) != len(data['info'])):
        raise ValueError('同花顺涨停原因与收盘池不符')
    pools['zt']['reason'] = pools['zt'].code.map(reasons)
    flow = pd.read_csv(folder / 'flow/sina_flow.csv')
    if flow.code.duplicated().any() or not flow.trade_date.eq(day).all():
        raise ValueError('资金交易日或代码待核')
    snap = daily._with_sina_flow(snap, flow[['code','flow_close','flow_amount','net_main']])
    return snap, source, pools


def build(day):
    when = date.fromisoformat(day)
    snap, source, pools = snapshot(day)
    history = bars.load()
    history = history[history.date < day]
    prev = history.date.max()
    if exchange_calendar.next_session(date.fromisoformat(prev)) != when:
        raise ValueError('前一交易日日线待核')
    extra = bars.from_snapshot(snap, when)
    if len(extra) != len(snap):
        raise ValueError('报价中存在无效日线')
    history = bars.upsert(history, extra)
    features = daily._features(history)
    info = daily.load_info()
    info = info[info.name_date <= day]
    prior = daily._cached_pool(paths.day_dir(prev), 'zt')
    result = recap.build(day, features, pools, snap, None, info, previous=prev, prior_zt=prior, close_source=sources.SINA_SOURCE)
    summary = result['summary']
    active = snap[snap.name.map(board.tradable_name)]
    touch = {r.code for r in active.itertuples() if r.high == board.limit_up(r.preclose) > r.close}
    missed = sorted(touch - set(pools['zb'].code))
    summary['source'] = (f"事后重建，腾讯行情取于 {source['retrieved_at_range'][-1][:19].replace('T', ' ')}。"
                         f"非 ST 主板成交 {len(active)} 家。涨跌停及涨停原因标签取自同花顺，炸板取东财。另有 {'、'.join(missed)} 触价未计入炸板池。"
                         f"新浪个股净额按价格和成交额匹配 {summary['flow_count']} 家，缺直接日期和尾盘竞价确认。行业沿用既有资料，未核主板资金合计和分时净额。名单仅供回看")
    indices = paths.DATA / 'supplement-close' / f'{day}-sources' / 'indices.json'
    index = json.loads(indices.read_bytes())
    if index['day'] != day:
        raise ValueError('指数日期不符')
    summary['indices'] = index['rows']
    sealed = pools['zt'].set_index('code')
    for key in ('ladder', 'first'):
        frame = result['lists'][key]
        frame['reason'] = frame.code.map(sealed.reason)
    quotes = snap.set_index('code')
    prior_close = history.loc[history.date.eq(prev)].set_index('code').close
    packets = {}
    for key, frame in result['lists'].items():
        for row in frame.itertuples():
            q = quotes.loc[row.code]
            facts = packets.setdefault(row.code, dict(name=row.name, facts=[
                f'腾讯事后补取。{day} 开 {q.open:.2f}，高 {q.high:.2f}，低 {q.low:.2f}，收 {q.close:.2f}，昨收参考 {q.preclose:.2f}，涨跌 {q.pct:+.2f}%。',
                f'成交额 {q.amount/1e8:.2f} 亿元，换手 {q.turnover:.2f}%。行业沿用 {row.industry or "待核"}。公告待核。',
                f'新浪匹配净额 {q.net_main/1e4:+.2f} 万元，尾盘竞价覆盖待核。' if pd.notna(q.net_main) else '资金待核。'
            ]))['facts']
            if len(facts) == 3 and prior_close.get(row.code) != q.preclose:
                facts.append('昨收参考价与前日收盘不一致，权益事项待核。')
            if key in ('first','ladder'):
                z = sealed.loc[row.code]
                detail = f'{int(row.boards)} 板，首封 {z.first_seal}，末封 {z.last_seal}，开板 {z.breaks} 次，封单 {z.seal_fund/1e4:.2f} 万元'
            else:
                detail = f'成交量为前五日均量 {row.vol_x:.2f} 倍，距十日线 {row.ma10_gap:+.2f}%'
            if key == 'pullback':
                detail += f'，距涨停 {int(row.since_zt)} 天，较六日高收盘 {row.drawdown:+.2f}%'
            facts.append(f'重建{report.LIST_TITLES[key]}，{detail}。')
    return result, history, packets, sealed.last_seal.to_dict()


def write(day):
    result, history, packets, seals = build(day)
    folder = paths.DATA / 'supplement-close' / f'{day}-sources'
    daily._write_text(json.dumps(dict(day=day, stocks=packets), ensure_ascii=False), folder / 'review-input.json')
    s, lists, fate = result['summary'], result['lists'], result['fate']
    recent = daily._summaries(str(date.fromisoformat(day) - timedelta(days=1)), 4) + [s]
    title = f'{day} 主板事后复盘'
    leaders = '、'.join(lists['ladder'].loc[lists['ladder'].boards.eq(s['top_boards']), 'name'])
    headline = (f"主板涨停 {s['zt']} 家，炸板 {s['zb']} 家，跌停 {s['dt']} 家。"
                f"{leaders} 同为 {s['top_boards']} 板。昨日涨停 {s['y_zt']} 家，今日 {len(lists['ladder'])} 家连板。")
    text = [f'# {title}', '', headline, '', report.indices_text(s), '',
            f"上涨 {s['up']} 家，下跌 {s['down']} 家，成交 {s['amount']} 亿元。四榜去重 {len(packets)} 只。", '',
            s['source'], '', *report._trend(recent), '', *report._fate_section(s['fate'], fate, report.fate_note(s)),
            '', '## 连板梯队', '', *report._ladder(lists['ladder']), '', '## 热点行业', '',
            *[f"- {h['industry']} 涨停 {h['zt']} 家，{'、'.join(h['names'])}" for h in s['hot']]]
    for key, cols, name, how in report.LISTS:
        frame = lists[key]
        text += ['', f'## {name} · {len(frame)} 只', '', how, '']
        for start in range(0, len(frame), report.SHOW):
            block = report._table(frame.iloc[start:start+report.SHOW], cols)
            text += block[2:] if start else block
    cards = trend.cards(history, set(packets) | set(fate.code), date.fromisoformat(day))
    body = [web.nav('复盘'), '<main class="wrap">', web._header(title, datetime.now()),
            f'<p class="lead">事后重建 · {web._e(headline)}</p>',
            f'<p class="recovery-links"><a class="more" href="决策.html">返回决策</a><a class="more" href="AI研究.html#{day}">逐股研究</a></p>',
            f'<details><summary>来源与缺口 · 新浪个股资金</summary><p class="note">{web._e(s["source"])}</p></details>',
            web._hero(s, lists['ladder'], recent, lists),
            web._section('lists', '重建四榜', web._lists(lists), '仅作事后复盘'),
            web._section('ladder', '连板梯队', web._ladder(lists['ladder'])),
            web._section('fate', '昨日涨停去向', web._fate(s, fate)),
            web._section('hot', '热点行业', web._hot(s)),
            web._section('trend', '近几个交易日', web._trend(recent)), '</main>',
            web.CARD.replace('<a id="card-stock"', f'<a id="card-review" data-day="{day}">查看当日研究</a> <a id="card-stock"'),
            f'<script type="application/json" id="cards">{web._json(web._card_data(lists, fate, cards, seals))}</script>']
    page = web._doc(title, '\n'.join(body), web.SCRIPT + web.CARD_SCRIPT,
                    '.recovery-links{display:flex;gap:12px;margin:12px 0}.recovery-links a{display:flex;align-items:center;min-height:44px}')
    daily._write_text(page, paths.REPORTS / f'{day}-事后复盘.html')
    daily._write_text('\n'.join(text), paths.REPORTS / f'{day}-事后复盘.md')
    print(day, {k:len(v) for k,v in lists.items()}, len(packets))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('day', type=lambda d: date.fromisoformat(d).isoformat())
    write(parser.parse_args().day)
