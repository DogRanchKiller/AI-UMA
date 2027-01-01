"""本机决策补数。独立于复盘和发布；离线出页只读已落盘的同日截面。"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone

import requests

from . import allocation, net, paths, sources


CN = 'https://www.cninfo.com.cn'
BJ = timezone(timedelta(hours=8))
ERRORS = (requests.RequestException, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError)


def read(day, *, previous_funds=True):
    try:
        data = json.loads((paths.DATA / 'decision' / f'{day}.json').read_text(encoding='utf-8'))
        if data.get('day') == day and all(isinstance(data.get(k), dict) for k in ('reports', 'quotes', 'news', 'funds')):
            return data
    except (OSError, ValueError, AttributeError):
        pass
    funds = {}
    if previous_funds:
        folder = paths.DATA / 'decision'
        previous = max((f.stem for f in folder.glob('????-??-??.json') if f.stem < day), default=None)
        if previous:
            funds = read(previous, previous_funds=False)['funds']
    return dict(day=day, reports={}, quotes={}, news={}, funds=funds)


def trial_feed(day, added):
    """只读原档匹配、恰好覆盖新增名单的独立补查包。"""
    folder = paths.DATA / 'decision'
    try:
        data = json.loads((folder / 'trials' / f'{day}.json').read_text(encoding='utf-8'))
        if (data['day'] == day and batch_time(data['updated'])
                and data['srcHash'] == hashlib.sha256((folder / f'{day}.json').read_bytes()).hexdigest()
                and all(isinstance(data[k], dict) and data[k].keys() == added
                        and all(isinstance(v, dict) for v in data[k].values())
                        for k in ('quotes', 'news', 'reports'))):
            return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _number(v):
    if v in ('', None, '--', '-'):
        return None
    value = float(v)
    return value if math.isfinite(value) else None


def _sina_report(code, day):
    payload = net.get_json('https://quotes.sina.cn/cn/api/openapi.php/CompanyFinanceService.getFinanceReport2022',
                           dict(paperCode=code, source='gjzb', type=0, page=1, num=5), retries=1)['result']
    if payload['status']['code'] != 0:
        raise ValueError('新浪财报状态异常')
    reports = {}
    for key, row in payload['data']['report_list'].items():
        period = date.fromisoformat(key).isoformat()
        published = date.fromisoformat(row['publish_date']).isoformat()
        if not period <= published <= day or row['rCurrency'] != 'CNY':
            continue
        fields = {x['item_field']: x for x in row['data']}
        values = {k: _number(fields.get(f, {}).get('item_value')) for k, f in (
            ('profit', 'PARENETP'), ('revenue', 'BIZTOTINCO'), ('core', 'NPCUT'), ('ocf', 'MANANETR'),
            ('debt', 'ASSLIABRT'), ('roe', 'ROEWEIGHTED'), ('eps', 'EPSBASIC'), ('bv', 'NAPS'))}
        if values['profit'] is None:
            continue
        yoy = _number(fields['PARENETP'].get('item_tongbi'))
        reports[period] = dict(values, period=period, published=published, source='新浪',
                               yoy=None if yoy is None else round(yoy * 100, 3))
    period = max(reports)
    latest = reports[period]
    year = int(period[:4]) - 1
    annual = reports.get(f'{year}-12-31', {}).get('eps')
    prior = reports.get(str(year) + period[4:], {}).get('eps')
    if period.endswith('12-31'):
        latest['ttm'] = latest['eps']
    elif None not in (annual, prior, latest['eps']):
        latest['ttm'] = annual + latest['eps'] - prior
    return latest


def _em_reports(codes, day):
    # 缺项合批一次。榜单里可能横跨两个披露期，保留每股已披露的最新一期。
    wanted = {c[2:]: c for c in codes}
    symbols = ','.join(f'"{n}"' for n in wanted)
    query = dict(reportName='RPT_LICO_FN_CPD', columns='ALL', pageNumber=1, pageSize=500,
                 filter=f'(SECURITY_CODE in ({symbols}))(NOTICE_DATE<=\'{day}\')',
                 sortColumns='REPORTDATE', sortTypes='-1', source='WEB', client='WEB')
    response = net.get_json('https://datacenter-web.eastmoney.com/api/data/v1/get', query, retries=1)
    result = {}
    for row in response['result']['data']:
        c = wanted[row['SECURITY_CODE']]
        period, published, changed = (date.fromisoformat(row[k][:10]).isoformat()
                                      for k in ('REPORTDATE', 'NOTICE_DATE', 'UPDATE_DATE'))
        if not period <= published <= day or changed > day or period <= result.get(c, {}).get('period', ''):
            continue
        if _number(row['PARENT_NETPROFIT']) is not None:
            result[c] = dict(period=period, published=published, source='东财', profit=_number(row['PARENT_NETPROFIT']),
                             revenue=_number(row['TOTAL_OPERATE_INCOME']), roe=_number(row['WEIGHTAVG_ROE']),
                             bv=_number(row['BPS']), yoy=_number(row['SJLTZ']), eps=_number(row['BASIC_EPS']),
                             ocfps=_number(row['MGJYXJJE']))
    return result


def _quotes(codes, stocks, day):
    result = {}
    seen = set()
    for c, fields in sources.qq_lines(codes):
        if c in seen:
            result.pop(c, None)
            continue
        seen.add(c)
        if (c not in codes or len(fields) < 47 or fields[2] != c[2:] or not fields[30].isdigit()
                or len(fields[30]) != 14 or fields[30][:8] != day.replace('-', '') or fields[30][8:] < '150000'
                or _number(fields[3]) != stocks[c]['close']):
            continue
        result[c] = {'pe': _number(fields[39]) or None, 'pb': _number(fields[46]) or None}
    return result


def multiples(close, quote, report):
    result = {}
    for key, basis in [('pe', 'ttm'), ('pb', 'bv')]:
        value = quote.get(key)
        if value:
            result[key] = value
            result[key + 'Source'] = '腾讯'
        elif report.get(basis):
            result[key] = round(close / report[basis], 2)
            result[key + 'Source'] = report['source'] + '财报估算'
    return result


def _announcements(codes, start, day, ids=None):
    wanted = {c[2:]: c for c in codes}
    source = '巨潮' if ids is not None else '东财'
    if ids is not None:
        query = dict(pageNum=1, pageSize=30, column='sse', tabName='fulltext', isHLtitle='false',
                     stock=';'.join(f'{n},{ids[n]}' for n in wanted), seDate=f'{start}~{day}')
        # 共用行情会话带东财 Referer，巨潮对此返回 HTTP 200 空正文。
        with requests.Session() as session:
            session.trust_env = False
            rows = []
            total = None
            while True:
                response = session.post(CN + '/new/hisAnnouncement/query', data=query, timeout=8)
                response.raise_for_status()
                data = response.json()
                if total is None:
                    total = data['totalAnnouncement']
                if total != data['totalAnnouncement'] or not 0 <= total <= 300:
                    raise ValueError('巨潮公告总数异常')
                rows.extend(data['announcements'])
                if not data.get('hasMore'):
                    break
                if not data['announcements'] or len(rows) >= total:
                    raise ValueError('巨潮公告分页异常')
                query['pageNum'] += 1
                time.sleep(.6)
            if total != len(rows):
                raise ValueError('巨潮公告未取全')
    else:
        query = dict(sr=-1, page_size=100, page_index=1, ann_type='A', stock_list=','.join(wanted),
                     begin_time=start, end_time=day)
        reply = net.get_json('https://np-anotice-stock.eastmoney.com/api/security/ann', query, retries=1)
        rows = reply['data']['list']
        if reply['success'] != 1 or reply['data']['total_hits'] != len(rows):
            raise ValueError('东财公告未取全')
    result = {c: dict(source=source, rows=[]) for c in codes}
    seen = set()
    for row in rows:
        if ids is not None:
            path = row['adjunctUrl']
            if not re.fullmatch(r'finalpage/\d{4}-\d{2}-\d{2}/\d+\.pdf', path, re.I):
                raise ValueError('非公告原文')
            published, title = path.split('/')[1], row['announcementTitle']
            matches = [wanted[row['secCode']]]
            url = 'https://static.cninfo.com.cn/' + path
        else:
            published, title = row['notice_date'][:10], row['title']
            matches = [wanted[x['stock_code']] for x in row['codes'] if x['stock_code'] in wanted]
            if not matches or not re.fullmatch(r'AN\d+', row['art_code']):
                raise ValueError('公告代码不符')
            url = f"https://data.eastmoney.com/notices/detail/{matches[0][2:]}/{row['art_code']}.html"
        if not start <= date.fromisoformat(published).isoformat() <= day or not title:
            raise ValueError('公告日期或标题异常')
        for c in matches:
            if (c, url) in seen:
                raise ValueError('公告重复')
            seen.add((c, url))
            result[c]['rows'].append(dict(day=published, title=title, url=url))
    return result


def _series(rows, start, day, *, require_today=True):
    values = {}
    for d, raw in rows:
        d = date.fromisoformat(d).isoformat()
        if start <= d <= day:
            v = _number(raw)
            if d in values or not v or v <= 0:
                raise ValueError('ETF 日期重复或数据错误')
            values[d] = v
    if not values or (require_today and day not in values):
        raise ValueError('ETF 尚缺当日数据')
    return values


def _nav(c, start, day, dates, attempt):
    def nav():
        r = net.get_json('https://stock.finance.sina.com.cn/fundInfo/api/openapi.php/CaihuiFundInfoService.getNav',
                         dict(symbol=c[2:], datefrom=start, dateto=day, page=1, num=60), retries=1)
        return _series(((x['fbrq'][:10], x['jjjz']) for x in r['result']['data']['data']), start, day, require_today=False)

    def ths_nav():
        r = net.get_json('https://fund.10jqka.com.cn/data/client/myfund/' + c[2:], retries=1)
        return _series(((x['enddate'], x['net']) for x in r['data'] if x['code'] == c[2:]), start, day, require_today=False)

    unit = attempt(c + ' 新浪净值', nav) or {}
    alternate = (attempt(c + ' 同花顺净值', ths_nav) or {}) if dates - unit.keys() else {}
    return unit, alternate


def _fund(fund, start, day, attempt, openings=None):
    c = fund['code']
    index = fund['benchmark'].split()[0]

    def prices(rows):
        close = _series(((d, price) for d, _, price in rows), start, day)
        if openings is not None:
            raw = next(o for d, o, _ in rows if d == day)
            try:
                value = _number(raw)
            except (ValueError, TypeError):
                value = None
            if value and value > 0:
                openings[c] = dict(open=value, close=close[day])
        return close

    def qq():
        r = net.get_json('https://web.ifzq.gtimg.cn/appstock/app/fqkline/get',
                         {'param': f'{c},day,{start},{day},60,'}, retries=1)
        return prices([(x[0], x[1], x[2]) for x in r['data'][c]['day']])

    def sina():
        rows = net.get_json('https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData',
                            dict(symbol=c, scale=240, ma='no', datalen=60), retries=1)
        return prices([(x['day'], x.get('open'), x['close']) for x in rows])

    def tri():
        r = net.get_json('https://www.csindex.com.cn/csindex-home/perf/index-perf',
                         dict(indexCode=index, startDate=start.replace('-', ''), endDate=day.replace('-', '')), retries=1)
        return _series(((x['tradeDate'], x['close']) for x in r['data'] if x['indexCode'] == index), start, day, require_today=False)

    close = attempt(c + ' 腾讯', qq)
    source = '腾讯' if close else '新浪'
    close = close or attempt(c + ' 新浪', sina)
    if not close:
        return {}
    unit, alternate = _nav(c, start, day, close.keys(), attempt)
    level = attempt(c + ' 全收益', tri) or {}
    return {d: [p, unit.get(d, alternate.get(d)), level.get(d), source,
                '新浪' if d in unit else '同花顺' if d in alternate else None] for d, p in close.items()}


def extend_funds(funds, snapshots):
    for fund in funds['funds']:
        end = fund['rows'][-1][0]
        rows = snapshots.get(fund['code'], {})
        extra = [[d, *rows[d][:3]] for d in sorted(rows) if end < d <= funds['day']]
        if extra:
            fund['dividendEnd'] = end
            fund['rows'].extend(extra)
        latest = rows.get(fund['rows'][-1][0], [])
        if latest and latest[:3] == fund['rows'][-1][1:4]:
            fund['latestSource'] = latest[3]
            fund['navSource'] = latest[4] if len(latest) > 4 else '新浪'


def batch_time(stamp):
    if not isinstance(stamp, str) or len(stamp) < 16:
        return None
    try:
        at = datetime.fromisoformat(stamp)
        return at.astimezone(BJ) if at.tzinfo else at.replace(tzinfo=BJ)
    except (ValueError, OverflowError):
        return None


def d1_continuity(day):
    """只读检查截至指定收盘日的首个断点，不结算、不向后跳日。"""
    from . import decision_sim, exchange_calendar, sim_review

    now = datetime.now(BJ)
    when = date.fromisoformat(day)
    if str(when) != day or when > now.date() or not exchange_calendar.is_session(when):
        raise ValueError('须指定已知交易日')
    check = dict(day=day, last_book=None, pending=None, plan=None, issue='', missing=[])
    try:
        state, history, issue = decision_sim._ledger(day, False, now)
        if history:
            check['last_book'] = history[-1]['day']
            if not sim_review.balanced(state, check['last_book']):
                check['missing'].append(f"{check['last_book']} 账本余额或估值待核")
        if match := re.fullmatch(r'(\d{4}-\d\d-\d\d) 待结算，暂停新预案', issue):
            pending = check['pending'] = match[1]
            path = decision_sim._root()/'plans'/f'{pending}.json'
            if path.is_file():
                plan = decision_sim._read(path)
                decision_sim._seal_target(plan, datetime.fromisoformat(plan['sealed']), pending)
                check['plan'] = pending
            if not paths.paused(pending) and (check['plan'] or state['account']['positions']) and not decision_sim._market(pending):
                check['missing'].append(f'{pending} 缺有效正式收盘档 daily/{pending}/market.csv，须核对原件')
        check['issue'] = '，'.join(filter(None, [issue, *check['missing']]))
    except sim_review.ERRORS:
        check['issue'] = 'D1 账本或预案日期、版本、内容待核'
    return check


def refresh(data, log):
    from . import decision_auto, decision_sim, evidence

    desk = data['desk']
    day, stocks = desk['day'], desk['stocks']
    listed = [c for c in data['market'][day]['lists'] if c in stocks]
    extra = sorted(decision_sim.exposure(day)) + decision_auto.shortlist(data, evidence.flows(day))
    codes = list(dict.fromkeys(c for c in listed + extra if c in stocks))
    cache = read(day)
    folder = paths.DATA / 'decision'
    folder.mkdir(parents=True, exist_ok=True)
    failures = []

    def attempt(label, fn, *args):
        try:
            return fn(*args)
        except ERRORS as exc:
            failures.append(f'{label} {type(exc).__name__}')
            return None

    for i in range(0, len(codes), 60):
        batch = codes[i:i+60]
        cache['quotes'].update(attempt('腾讯估值', _quotes, batch, stocks, day) or {})
    start = str(date.fromisoformat(day) - timedelta(days=6))

    def directory():
        rows = net.get_json(CN + '/new/data/szse_stock.json', retries=1)['stockList']
        return {x['code']: x['orgId'] for x in rows if x.get('orgId') and x.get('code')}

    ids = attempt('巨潮代码', directory) or {}
    missing = []
    for i in range(0, len(codes), 10):
        batch = codes[i:i+10]
        news = attempt('巨潮公告', _announcements, batch, start, day, ids)
        if news:
            cache['news'].update(news)
        else:
            missing.extend(batch)
        time.sleep(.6)
    if missing:
        cache['news'].update(attempt('东财公告', _announcements, missing, start, day) or {})
    openings = {}
    for fund in allocation.build(day)['funds']:
        rows = _fund(fund, str(date.fromisoformat(day) - timedelta(days=45)), day, attempt, openings)
        stored = cache['funds'].setdefault(fund['code'], {})
        for d, values in rows.items():
            prior = stored.get(d)
            if prior and prior[0] == values[0]:
                if values[1] is None and prior[1] is not None:
                    values[4] = '存档'
                values[1:3] = [v if v is not None else prior[k] for k, v in enumerate(values[1:3], 1)]
            stored[d] = values
        for i, label in ((0, '收盘'), (1, '净值'), (2, '全收益')):
            if day not in stored or stored[day][i] is None:
                failures.append(f"{fund['code']} {label}待公布或未取到")

    missing = []
    consecutive = 0
    for i, c in enumerate(codes):
        report = attempt(c + ' 新浪财报', _sina_report, c, day)
        if report:
            cache['reports'][c] = report
            consecutive = 0
        else:
            missing.append(c)
            consecutive += 1
        time.sleep(.7)
        if consecutive == 3:
            missing.extend(codes[i+1:])
            break
    if missing:
        for code, report in (attempt('东财财报', _em_reports, missing, day) or {}).items():
            if report['period'] > cache['reports'].get(code, {}).get('period', ''):
                cache['reports'][code] = report
    now = datetime.now(BJ)
    cache.update(updated=now.replace(tzinfo=None).isoformat(timespec='minutes'), collected_at=now.isoformat(),
                 start=start, failures=failures)
    target = folder / f'{day}.json'
    # 以采集结束时间为准，跨午夜或预案已封存的批次不能再流入事前研究。
    late = str(now.date()) != day or decision_sim.sealed_extra(day, ()) is not None
    if not paths.core_only() and not late and paths.HOME != paths.ROOT and paths.research_jobs():
        from . import scout_archive
        saved = scout_archive.first_seal(day)
        late = bool(saved and saved.get('independent'))
    if late:
        target = folder / 'supplements' / day / f'{now:%Y%m%dT%H%M%S%f}.json'
        target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix('.tmp')
    tmp.write_text(json.dumps(cache, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    tmp.replace(target)
    if late:
        log(f'决策 {day} 跨日或已封存，仅另存补查 {target.name}，未更新原档及预案')
        return None
    research = paths.DATA/'income-forward'
    if not paths.core_only() and (research/'registration.json').is_file() and openings:
        from . import income_forward
        try:
            income_forward.save_funds(day, openings, cache['funds'])
        except (OSError,ValueError) as exc:
            log(f'长期 ETF 开盘存档未更新：{exc}')
    log(f"决策 {day} 四榜 {len(listed)}，另核 {len(codes)-len(listed)}，财报 {len(cache['reports'])}，行情估值 {len(cache['quotes'])}，"
        f"公告核对 {len(cache['news'])}，ETF 当日 {sum(day in rows for rows in cache['funds'].values())}，"
        f"异常 {len(failures)}：{'、'.join(failures[:5])}")
    return cache


def settle(data, *, update=False):
    """从发现截面和本地补数准备 D1，默认只读。写账和封存条件由 report 判断。"""
    from . import decision_auto, decision_sim, evidence

    source = data['desk']
    day = source['day']
    market = data['market'][day]
    if not source['stocks'] or day not in data['dates']:
        raise ValueError('缺少同日主板数据')
    end = data['dates'].index(day) + 1
    stocks = {}
    for code, quote in source['stocks'].items():
        series = data['price'].get(code, [])[:end]
        stocks[code] = dict(quote, series=series, lists=market['lists'].get(code, '' if market['complete'] else None))
    feed = read(day)
    candidates = list(market['lists'])
    flows = evidence.flows(day)
    extra = decision_sim.sealed_extra(day, candidates)
    if extra is None:
        extra = decision_auto.shortlist(data, flows)
    quotes = feed.pop('quotes')
    feed['values'] = {c: multiples(stocks[c]['close'], quotes.get(c, {}), feed['reports'].get(c, {}))
                      for c in set(candidates + extra) | quotes.keys() | feed['reports'].keys() if c in stocks}
    funds = allocation.build(day)
    extend_funds(funds, feed.pop('funds'))
    feed['complete'] = market['complete']
    summary = evidence._summary(day) or {}
    result = dict(day=day, stocks=stocks, recap={k: summary.get(k) for k in ('mood', 'zt', 'zb', 'dt')},
                  breadth=source['breadth'], candidates=candidates, extra=extra, feed=feed,
                  fallback=day != data['dates'][-1], flows=flows, allocation=funds)
    result['simulation'] = decision_sim.report(dict(result, overhead=source['overhead']), update=update)
    return result


def research(data, settled):
    """八类研究只用原批名单和预案，补查重筛的新增股票不在研究范围内。"""
    from . import strategy_review

    end = data['dates'].index(settled['day']) + 1
    try:
        return strategy_review.build(dict(settled, dates=data['dates'][:end]))
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        from . import daily
        daily.log(f'自动研究记录未生成 {type(exc).__name__} {str(exc)[:120]}')


def _seal_scan(day, log, data=None):
    from . import scout_archive
    if paths.HOME == paths.ROOT or not paths.research_jobs():
        return
    # 香港 18:00 重核日线和四榜，16:35 的初版会被它更新。留到晚间补数后再绑定原件。
    if (paths.HOME/'scout-approvals/market.json').is_file() and datetime.now(BJ).hour < 19:
        log(f'{day} 等晚间收盘复核和补数后封存独立扫描')
        return
    version = scout_archive.freeze(day, 'seal', discovery=data, once=True)
    log(f'{day} 事前扫描版本 {version}')
    if data is not None:
        saved = scout_archive.first_seal(day)
        if saved and saved.get('independent'):
            from . import scout_pipeline
            folder = paths.DATA/'scout'/day/version
            grant = paths.HOME/'scout-approvals'/version/'grants.json'
            if not grant.exists() and (grant.parent.parent/'market.json').is_file():
                scout_pipeline.authorize(saved, grant, log)
            if grant.is_file() or not any(folder.glob('review-*.json')):
                try:
                    grants = json.loads(grant.read_bytes(), object_pairs_hook=scout_pipeline.gate._unique) if grant.is_file() else None
                    if not grants and any(folder.glob('review-*.json')):
                        return version
                    report = scout_pipeline.review(day, grants=grants)
                    ready = sum(r['status'] == '事前复核通过' for r in report['stocks'].values())
                    log(f'{day} 独立扫描事前复核通过 {ready} 只')
                except scout_archive.BAD as exc:
                    log(f'{day} 事前复核待核：{type(exc).__name__}')
    return version


def main():
    from . import daily, discover

    if not paths.private_jobs():
        raise RuntimeError('此目录未启用决策补数')
    if sys.argv[1:2] == ['continuity'] and len(sys.argv) == 3:
        print(json.dumps(d1_continuity(sys.argv[2]), ensure_ascii=False))
        return
    try:
        if sys.argv[1:] == ['weekly']:
            from . import method_study
            from .resource_guard import heavy
            with heavy('methods'):
                method_study.main()
            daily.log('决策周检：历史方法对照已重算')
        elif sys.argv[1:] not in ([], ['offline'], ['settle']):
            raise ValueError('用法：python -m ashare.decision_feed [weekly|offline|settle|continuity YYYY-MM-DD]')
        core = paths.core_only()
        if core and sys.argv[1:] in ([], ['settle']):
            from . import day_status
            ready, reason = day_status.close_check(str(datetime.now(BJ).date()))
            if not ready:
                raise ValueError(f'{reason}，D1 不结算、不封预案')
        data = discover.build(daily.load_info())
        day = data['desk']['day']
        independent = in_window = False
        if sys.argv[1:] == []:
            if day != data['dates'][-1]:
                raise ValueError('本次行情已回退，不补旧截面')
            if str(datetime.now(BJ).date()) != day:
                raise ValueError('尚无今天的收盘截面，跳过旧日补数')
            batch = refresh(data, daily.log)
            now = datetime.now(BJ)
            in_window = not core and str(now.date()) == day and '15:00' <= now.strftime('%H:%M') < '21:38'
            if batch is None:
                if paths.unified() and str(now.date()) == day and now.strftime('%H:%M') >= '20:45':
                    from . import evidence, finance_packet
                    supplement = finance_packet.closing_feed(day, now.replace(hour=20, minute=45, second=0, microsecond=0), now)
                    if daily.write_stock_page(data, daily.log, dict(day=day, feed=supplement, flows=evidence.flows(day))):
                        daily.refresh_local_pages(day, daily.log)
                if in_window:
                    _seal_scan(day, daily.log, data)
                return
            if in_window and paths.HOME != paths.ROOT and paths.research_jobs():
                check = d1_continuity(day)
                if check['pending'] and check['pending'] < day and check['missing']:
                    daily.log(f"D1 上次结算 {check['last_book'] or '未见'}，{check['issue']}，独立扫描今日市场")
                    _seal_scan(day, daily.log, data)
                    independent = True
        save_research = sys.argv[1:] in ([], ['settle'])
        settled = settle(data, update=save_research and not independent)
        sim = settled['simulation']
        plan = sim['plan']
        daily.log(f"D1 {plan['day']} → {plan['target']} {sim['issue'] or plan.get('sealed', '预览')}，"
                  f"预案 {sum(bool(r['qty']) for r in plan['rows'])} 笔，已结算 {sim['sessions']} 日")
        # 巡检会对缺失的八类研究重跑 settle，不能让出页失败留下这个缺口。
        if save_research:
            from . import strategy_review
            settled['autoResearch'] = research(data, settled)
            strategy_review.save(settled)

        from . import web_decision
        study = web_decision.build_from_settlement(data, settled)
        daily._write_text(web_decision.page(study), paths.REPORTS / '决策.html')
        daily._write_text(web_decision.markdown(study), paths.REPORTS / '决策.md')
        stock_ready = bool(study['stocks']) and daily.write_stock_page(data, daily.log, study)
    except Exception as exc:
        daily.log(f'决策更新失败：{type(exc).__name__} {str(exc)[:120]}')
        raise

    if core:
        if stock_ready:
            daily.refresh_local_pages(study['day'], daily.log)
        return
    if not sys.argv[1:] and in_window and not independent and (plan.get('sealed') or sim['issue']):
        _seal_scan(day, daily.log, data)

    # 本机日常补数已完成，研究只读存档；失败不能把已完成的 D1 结算报成失败。
    if study['stocks']:
        from . import trend_research
        try:
            daily.log('趋势研究 ' + trend_research.refresh(paths.DATA, paths.REPORTS))
        except Exception as exc:
            daily.log(f'趋势研究未更新：{type(exc).__name__} {str(exc)[:120]}')
    if not sys.argv[1:]:
        try:
            from .lab.__main__ import refresh as refresh_lab
            result = refresh_lab(expected_day=plan['day'])
        except Exception as exc:
            daily.log(f'模型研究未更新：{type(exc).__name__} {str(exc)[:120]}')
        else:
            daily.log(result)
            if paths.private_jobs():
                from . import dialogue
                dialogue.refresh()
            try:
                web_decision.refresh_insights(data, study, ('validation',))
                daily._write_text(web_decision.page(study), paths.REPORTS / '决策.html')
                daily._write_text(web_decision.markdown(study), paths.REPORTS / '决策.md')
            except Exception as exc:
                daily.log(f'模型研究已生成，决策页未刷新：{type(exc).__name__} {str(exc)[:120]}')

    if stock_ready:
        daily.refresh_local_pages(study['day'], daily.log)

    # 白天补数后同步本机核对页。晚间补漏由日终巡检统一出报告。
    if not sys.argv[1:] and study['stocks'] and datetime.now(BJ).strftime('%H:%M') < '21:30':
        from . import automation
        try:
            issues = automation._audit(study['day'], False)
            daily.log(f"{study['day']} 补数后核对，待核 {len(issues)} 项")
        except Exception as exc:
            daily.log(f'补数后核对页未更新：{type(exc).__name__} {str(exc)[:120]}')


if __name__ == '__main__':
    main()
