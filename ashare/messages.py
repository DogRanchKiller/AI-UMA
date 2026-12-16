"""从分钟回放生成本机消息和脱敏手机预览。没有发送端。"""
import json
from datetime import date, datetime, timedelta

from . import assets, exchange_calendar, paths, radar, web
from .daily import _write_text


def _interruptions(data):
    # 同一来源连续缺档只留一个起点；午休前后不合并。
    groups = {}
    for entry in data['missing']:
        hm, scope = entry.split()
        groups.setdefault((scope, '整档缺失或无效'), []).append((hm, 0))
    for hm, scope, issues in data.get('gaps', []):
        for reason, count in issues.items():
            groups.setdefault((scope, reason), []).append((hm, count))
    for (scope, reason), points in groups.items():
        record = None
        for hm, count in points:
            current = datetime.strptime(hm, '%H:%M')
            if record is None or current != previous + timedelta(minutes=1):
                if record:
                    yield record
                record = dict(at=hm, title=scope+'名单' if scope == '固定' else '主板轮巡',
                              reason=reason, slots=0, hits=0, tags=['缺数'], key=f'{scope}/{reason}/{hm}')
            record.update(end=hm, slots=record['slots']+1, hits=record['hits']+count)
            previous = current
        yield record


def build(data):
    day, through = data['day'], data['through']
    rows = list(_interruptions(data))
    latest = {}
    sampled = usable = 0
    for code, stock in data['stocks'].items():
        if stock.get('at', '')[:5] == through:
            sampled += 1
            usable += int(bool(stock.get('checks')))
        active = {}
        for event in stock['events']:
            at = event['at']
            if event['label'] == '缺数中断':
                active.clear()
                if at[:5]+' '+('轮巡' if stock['outside'] else '固定') in data['missing']:
                    continue
                changes = [('缺数', '观察中断', [])]
            else:
                if event['label'] == '重新观察':
                    active.clear()
                changes = []
                for field, tag, text in [('off','风险','失效'), ('lost','缺数','转待核'), ('on','机会','符合')]:
                    ids = event.get(field, [])
                    if not ids:
                        continue
                    if field == 'on' and event['label'] == '重新观察':
                        tag, text = '重观', '重新观察'
                    changes.append((tag, text, ids))
                    for i in ids:
                        if field == 'on':
                            active[i] = at
                        else:
                            active.pop(i, None)
            if not changes:
                continue
            rows.append(dict(key=f'{code}/{at}', at=at, title=stock['name'], code=code, checked=stock['at'],
                             outside=stock['outside'], received=event.get('received'), basis=event['basis'],
                             tags=[tag for tag, _, _ in changes], changes=changes))
        # 只有最后仍能核实的那次触发可标为符合，不能用重触发给早先记录续期。
        for i, at in active.items():
            if stock.get('checks') and stock['checks'][i] and not (at < '13:00' <= through):
                latest.setdefault((code, at), []).append(i)
    for row in rows:
        row['key'] = day+'/'+row['key']
        if 'code' in row:
            row['current'] = latest.get((row['code'], row['at']), [])
    rows.sort(key=lambda r: (r['at'], r['key']), reverse=True)
    return dict(day=day, through=through, prior=data['prior'], sampled=sampled, usable=usable,
                reconstructed=data['reconstructed'], rows=rows)


def previews(result):
    """按分钟合并同档变化，预览只带类别、日期和分钟；重观不算新增。"""
    by_minute = {}
    for row in result['rows']:
        tags = set(row['tags']) - {'重观'}
        if tags:
            by_minute.setdefault(row['at'][:5], set()).update(tags)
    return [{'id': result['day']+'/'+hm, 'time': hm,
             'text': '、'.join(k for k in ('风险','缺数','机会') if k in tags)+'有变化，请到消息中心核对。'}
            for hm, tags in sorted(by_minute.items(), reverse=True)]


def payload(days):
    results = [build(data) for data in days]
    for result in results:
        result['previews'] = previews(result)
        # 合并后仅撤下已经没有有效条件的「机会」。同分钟的缺数和风险仍可追溯。
        remaining = {}
        for row in result['rows']:
            hm = row['at'][:5]
            tags = set(row['tags']) - {'重观'}
            if not row.get('current'):
                tags.discard('机会')
            remaining.setdefault(hm, set()).update(tags)
        for item in result['previews']:
            item['active'] = sorted(remaining[item['time']])
    next_day = exchange_calendar.next_session(date.fromisoformat(days[0]['day']))
    return dict(days=results, kinds=radar.KINDS, next=str(next_day) if next_day else '')


def write(days):
    encoded = json.dumps(payload(days), ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c')
    body = '''<main class="wrap discover inbox"><header class="top"><div><h1>消息中心</h1>
    <p id="asof-note"></p></div><div class="actions"><label>回看日期 <select id="date"></select></label>
    <label>分钟 <select id="minute"></select></label></div></header>
    <p id="sampling" role="status"></p>
    <div class="actions"><button class="link" id="refresh">刷新本机记录</button>
    <a class="link" id="radar" href="盘中跟踪.html">盘中条件跟踪</a>
    <a class="link" href="行情问答.html">行情问答</a></div>
    <details id="phone"><summary>手机通知未启用 · 查看记录</summary>
    <p>仅本机预览，未发送。每分钟合并一次，重新观察不重复提醒。机会失效或中断后撤下，跨分钟仅供回看。渠道和触发条件待选。</p>
    <div id="preview"></div></details>
    <div class="actions filters"><label>消息 <select id="category"><option>全部</option><option>机会</option><option>风险</option><option>缺数</option><option value="重观">重新观察</option></select></label>
    <label class="check"><input id="unread" type="checkbox">仅未读</label>
    <input id="search" type="search" aria-label="搜索名称或代码" placeholder="搜索名称或代码"></div>
    <div class="actions counts"><span role="status" id="count"></span><button class="link" id="reset" hidden>清除筛选</button>
    <button class="link" id="mark">筛选结果标为已读</button></div>
    <p class="note" id="storage" role="status"></p><div id="feed"></div>
    <button id="more" class="more" hidden>查看更多</button>
    <p class="note">最近五个有回放的日期。已读只保存在当前浏览器。风险指观察条件失效，缺数不算失效。时间为北京时间。</p>
    </main><script type="application/json" id="messages">''' + encoded + '</script>'
    css = assets.text('discover.css') + '''
    .inbox #sampling{font-size:14px;margin:12px 0 0;line-height:1.6}
    .inbox .actions{margin:4px 0}.inbox .filters{margin:14px 0 4px}
    .inbox .actions .link,.inbox details .link{display:inline-flex;align-items:center;min-height:44px;font-size:14px}
    .inbox .counts,.inbox .row{display:flex;align-items:baseline;justify-content:space-between;gap:4px 12px;flex-wrap:wrap}
    .inbox details{padding:0;margin:0;border-top:1px solid var(--line);overflow-wrap:anywhere}
    .inbox summary{color:var(--accent);padding:12px 0;line-height:1.55}
    .inbox #feed summary{display:block;color:var(--text);font-size:15px}
    .inbox #feed summary::-webkit-details-marker{display:none}
    .inbox small,.inbox .meta{color:var(--text2);font-size:13px;font-weight:400}
    .inbox .meta{display:block;margin-top:3px}.inbox .new{color:var(--accent)}
    .inbox #phone{border-bottom:1px solid var(--line)}.inbox #phone p{margin:0 0 10px}
    .inbox #preview{max-height:36dvh;overflow-y:auto;overscroll-behavior:contain}
    .inbox #preview button{display:flex;align-items:center;justify-content:space-between;gap:8px;width:100%;min-height:48px;text-align:left;border-top:1px solid var(--line);font-size:14px}
    .inbox #preview small{white-space:nowrap}.inbox #reset{margin-right:auto}
    .inbox #storage:empty{margin:0}.inbox details p{margin:4px 0}
    @media(max-width:640px){.inbox .filters input[type=search]{width:100%}.inbox .counts{gap:0 8px}}
    '''
    _write_text(web._doc('消息中心', web.nav('消息中心')+body, assets.text('messages.js'), css), paths.REPORTS/'消息中心.html')
