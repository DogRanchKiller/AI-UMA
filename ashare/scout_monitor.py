"""只读事前初筛和市场档案。按选股日分批观察，价格为元，涨跌为百分数。"""
from datetime import date
from itertools import islice
from math import isfinite

from . import board, brief_changes, exchange_calendar, scout_archive, scout_track


def _check(row, name, preclose, price):
    if board.clean_name(name) != board.clean_name(row['name']):
        return '名称待核'
    if not row['previous'] or preclose != row['previous']:
        return '昨收不衔接，价格口径待核'
    if not board.limit_down(preclose) <= price <= board.limit_up(preclose):
        return '价格越界待核'
    return ''


def _batch(data, horizon, day, closed, cache):
    scan = data['scan']
    days = []
    cursor = date.fromisoformat(data['day'])
    for _ in range(3):
        cursor = exchange_calendar.next_session(cursor) if cursor else None
        if cursor is None or str(cursor) > day or (str(cursor) == day and not closed):
            issue = '交易日历待核' if not cursor else '等待收盘' if str(cursor) == day else '未到期'
            days.append((str(cursor) if cursor else None, {}, set(), issue))
        else:
            if cursor not in cache:
                cache[cursor] = scout_track._archive(str(cursor))
            days.append((str(cursor), *cache[cursor]))

    stocks = {}
    for candidate in scan['candidates']:
        code = candidate['code']
        if code in stocks:
            continue
        stock = scan['universe'][code]
        name, base = stock['name'], stock['close']
        if (not board.is_main(code) or not board.tradable_name(name) or not stock['groups']
                or type(base) not in (float, int) or not isfinite(base) or base <= 0):
            raise ValueError('候选资料待核')
        results = []
        row = stocks[code] = dict(name=name, groups=stock['groups'], close=base, previous=base,
                                  results=results, events=[], low=base, high=None)
        # 只取原价变化，不把 scout_track 的模拟收益或假定成交写进观察记录。
        series = scout_track._series(code, base, days)
        for n, ((target, quotes, _, issue), point) in enumerate(zip(days, series), 1):
            q = quotes.get(code)
            reason = issue or (point['price'] if point['close'] is None else _check(row, q.name, q.preclose, q.close))
            # 缺中间一天时保留后续可核的原价变化，不能据此恢复跨日价格条件。
            price = q.close if point['close'] is not None and board.clean_name(q.name) == board.clean_name(name) else None
            results.append(dict(day=target, horizon=n, issue=reason, price=price,
                                pct=None if price is None else round(point['close'], 4)))
            if target and target < day and reason != '停牌':
                row['previous'] = None if reason else price
    order = list(stocks)
    if 'market' in data:
        market = data['market']
        order = [c for c in stocks if market[c]['eligible'] is True]
        for code in order:
            entry = market[code]['entry']
            stocks[code]['high'] = entry['high'] / 100
        order.sort(key=lambda c: (-market[c]['entry']['score'], -market[c]['entry']['ratio'], c))
    return dict(day=data['day'], target=data['target'], version=data['version'], at=data['at'],
                horizon=horizon, stocks=stocks, order=order, market='market' in data, changes=[])


class Monitor:
    """随 radar 的逐档回放重算，不续用上次运行的状态，也不前填轮巡价格。"""

    def __init__(self, day, *, closed=False):
        self.batches = []
        self.gaps = {}
        self.day = day
        self.closed = closed
        self.watch = set()
        cache = {}
        if not exchange_calendar.is_session(date.fromisoformat(day)):
            return
        for n, source in enumerate(islice(brief_changes._prior_days(day), 3), 1):
            try:
                data = scout_archive.first_seal(source)
                if data is None:
                    self.gaps[source] = '缺事前封存'
                    continue
                if data['changed']:
                    self.gaps[source] = '首版依据变动，待核'
                    continue
                batch = _batch(data, n, day, closed, cache)
            except scout_archive.BAD:
                self.gaps[source] = '事前原件或行情待核'
                continue
            self.batches.append(batch)
            self.watch.update(batch['stocks'])

    def observe(self, hm, samples):
        """samples 为本档通过 radar 时间、名称、累计量额检查的原始报价或缺数原因。"""
        for batch in self.batches:
            for code in samples.keys() & batch['stocks'].keys():
                row = batch['stocks'][code]
                q, issue = samples[code]
                if not issue:
                    issue = '报价异常' if q.get('error') else _check(row, q['name'], q.get('preclose'), q['price'])
                self._record(row, hm, None if issue else q['price'], issue, q if not issue else None)
            self._queue(batch, hm)

    @staticmethod
    def _record(row, hm, price, issue, q=None):
        state = '观察'
        if issue:
            state = '等待'
        elif price < row['low']:
            state, issue = '价格失效', '跌破观察下限'
        elif row['high'] is not None and price > row['high']:
            state, issue = '价格失效', '超过封存上限'
        point = dict(at=hm, price=price, state=state, issue=issue,
                     pct=None if price is None else round((price / row['close'] - 1) * 100, 4))
        if q:
            point.update(quote_at=q['quote_at'], collected_at=q['collected_at'])
        events = row['events']
        if not events or events[-1]['state'] != state or events[-1]['issue'] != issue:
            events.append(point)
        row['last'] = point

    @staticmethod
    def _queue(batch, hm):
        # 观察顺序只跳过同档已核实越界者。前项未知时暂停，不用后项冒充递补。
        order = []
        waiting = None
        for code in batch['order']:
            point = batch['stocks'][code].get('last')
            if not point or point['at'] != hm or point['state'] == '等待':
                waiting = code
                break
            if point['state'] == '观察':
                order.append(code)
                if len(order) == 2:
                    break
        current = dict(observe=order[0] if order else None, backup=order[1] if len(order) > 1 else None,
                       waiting=waiting)
        if current != batch.get('queue'):
            batch['changes'].append(dict(at=hm, **current))
            batch['queue'] = current

    def finish(self, through):
        for batch in self.batches:
            for row in batch['stocks'].values():
                if self.closed:
                    point = row['results'][batch['horizon'] - 1]
                    self._record(row, '收盘', None if point['issue'] else point['price'], point['issue'])
                last = row.get('last')
                if last and (self.closed or last['at'] == through):
                    row['current'] = last
                else:
                    row['current'] = dict(at=through, price=None, pct=None, state='等待', issue='本档无报价')
            if self.closed:
                self._queue(batch, '收盘')
        return dict(day=self.day, through=through, closed=self.closed, batches=self.batches, gaps=self.gaps,
                    basis='市场评估按封存评分和情景盈亏比，旧档按初筛顺序。下限取选股日未复权收盘价，上限取已封存情景价。仅描述观察条件，缺报价等待。')
