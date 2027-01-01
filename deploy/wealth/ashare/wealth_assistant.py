"""样例问答及正式私站的匿名行情解读。"""
from datetime import date
from math import isclose, isfinite
import re
from statistics import fmean
from time import monotonic

from . import ai_relay


def desk_reading(data, tape, code, topic, now):
    """仅外发服务端公开行情的数字和日期。原问、股票身份和账户均留在私站。"""
    topics = {'trend':'解释采样走势与区间', 'flow':'对照收盘涨跌和资金净额',
              'volume':'分析成交均价与量价关系'}
    topic, _, follow = topic.partition('/')
    if topic not in topics or follow not in ('', 'limits'):
        raise ValueError('未知行情主题')
    packet, sources = {}, []
    close = data['summary'].get(code)
    day = date.fromisoformat(data['marketDay'])
    if close and (day < now.date() or day == now.date() and now.hour >= 15):
        pct, flow = close[2:4]
        if all(x is None or type(x) in (int,float) and isfinite(x) for x in (pct,flow)) and (pct,flow) != (None,None):
            packet['收盘简报'] = dict(日期=str(day), 涨跌幅百分比=pct, 净额元=flow)
            sources.append(f'{day} 收盘简报' + ('（净额缺失）' if flow is None else ''))
    points = tape['rows'][code]
    if points:
        prices = [r[2] for r in points]
        last = points[-1]
        packet['腾讯分时'] = dict(日期=tape['day'], 起点=points[0][1], 截至=last[1], 采样数=len(points),
                                 首价=prices[0], 最低=min(prices), 最高=max(prices), 末价=last[2],
                                 昨收=tape['refs'].get(code), 累计成交手=last[4], 累计成交元=last[5])
        sources.append(f"腾讯分时 {tape['day']} {last[1]}（{len(points)} 点）")
    elif '竞价' in tape['phase']:
        auction = tape['auction'].get(code)
        if auction:
            fields = {'竞价价格元':auction['price']} if 'price' in auction else {'买一元':auction['bid'],'卖一元':auction['ask']}
            packet['集合竞价'] = dict(日期=tape['day'], 截至=auction['at'][11:19], **fields)
            sources.append(f"集合竞价 {tape['day']} {auction['at'][11:19]}")
        else:
            sources.append('缺当档竞价')
    else:
        sources.append('缺分时')
    if '收盘简报' not in packet:
        sources.append('缺收盘简报')
    if tape['day'] < str(now.date()) or tape['phase'] in ('盘中','上午','下午','尾盘') and (not points or points[-1][1]<now.strftime('%H:%M')):
        sources.append('历史采样，非实时')
    reply = dict(source=' · '.join(sources), at=now.isoformat(timespec='seconds'))
    if topic=='volume' and not points:
        return dict(reply, error='缺少可核对的成交量和均价。')
    if not packet or topic=='flow' and packet.get('收盘简报',{}).get('净额元') is None:
        return dict(reply, error='缺少可核对的资金净额。' if topic=='flow' else '缺少可核对的行情。')
    task = topics[topic]+('，重点复核这一判断的反证和需要补充的资料' if follow else '')
    instruction = (task+'。只解释给定历史样本，分时为抽样，成交量单位手，每手100股。'
                   '分开不同日期，缺失不补，不推断原因或后市，不作买卖建议。返回 JSON 对象，'
                   '仅含“解读”和“局限”两个字段，各写一句简短中文，前者引用事实，后者指出证据缺口。')
    call = {}
    started = monotonic()
    try:
        answer = ai_relay.ask_decision('Cedar', instruction, packet, timeout=20, receipt=call)
        if (not isinstance(answer,dict) or set(answer) != {'解读','局限'} or
                not all(isinstance(s,str) and 0 < len(s.strip()) <= 240 for s in answer.values())):
            raise ValueError('解读不完整')
        reply['text'] = answer['解读'].strip()+'\n'+answer['局限'].strip()
    except (OSError, ValueError):
        reply['error'] = '模型暂不可用或答复不完整。'
    reply['receipt'] = {k:call.get(k) for k in ('returned','actual_model','version','total_tokens','cost_fen')}
    reply['receipt'].update(ms=round((monotonic()-started)*1000),
                            digest=call.get('trace',{}).get('response_sha256'))
    return reply


def interpret(data, request):
    """只从服务端收盘档投影数字，问题、身份、代码和账户上下文留在本机。"""
    codes = request['objects']
    if not isinstance(codes, list) or not 1 <= len(codes) <= 2 or len(set(codes)) != len(codes):
        raise ValueError('请选择一只或两只股票')
    topic = request.get('topic', '涨跌与资金')
    if topic not in ('涨跌与资金', '净额差异', '数据局限'):
        raise ValueError('未知问题')
    packet = {}
    names = []
    for label, code in zip('甲乙', codes):
        name, _, pct, flow = data['summary'][code]
        if (type(pct) not in (int, float) or not isfinite(pct) or
                flow is not None and (type(flow) not in (int, float) or not isfinite(flow))):
            raise ValueError('收盘数据异常')
        packet[label] = {'涨跌幅百分比': pct, '净额万元': None if flow is None else round(flow/10000, 2)}
        names.append(f'{label}为{name}')
    local = answer(data, dict(question='、'.join(k[2:] for k in codes)+topic, page='市场'), [])
    missing = any(v['净额万元'] is None for v in packet.values())
    limits = {'单日数据不能说明原因。','单日数据不能说明后续走势。'}
    if missing:
        limits = {'缺少净额。'}
    if len(codes)==1:
        value = packet['甲']['涨跌幅百分比']
        observation = '甲收涨。' if value>0 else '甲收跌。' if value<0 else '甲收平。'
        choices = '甲收涨。/甲收跌。/甲收平。'
    else:
        key = '净额万元' if topic=='净额差异' else '涨跌幅百分比'
        a,b = [v[key] for v in packet.values()]
        label = '净额' if key=='净额万元' else '涨幅'
        choices = f'甲的{label}更高。/乙的{label}更高。/{label}相同。/净额无法比较。'
        observation = ('净额无法比较。' if None in (a,b) else f'{label}相同。' if a==b else
                       f'{"甲" if a>b else "乙"}的{label}更高。')
    try:
        result = ai_relay.ask(
            '判断收盘数据的'+topic+'。空值表示缺失。仅返回 JSON，观察和局限各原样选一句，保留句号。'
            '观察选项：'+choices+' 局限选项：缺少净额。/单日数据不能说明原因。/单日数据不能说明后续走势。缺净额优先说明。',
            packet, timeout=20)
        if not any(result=={'观察':observation,'局限':limit} for limit in limits):
            raise ValueError('解读与原档不符')
    except (OSError, ValueError):
        local['source'] += ' · AI 暂不可用，已显示本机记录'
        return local
    local['text'] = '，'.join(names)+'。'+result['观察']+'\n'+result['局限']+'\n'+local['text']
    local['source'] += ' · AI 解读，数字由本机核对'
    return local


def exit_review(data, horizon, objects=()):
    rows = [r for r in data['exits'] if not objects or r['code'] in objects]
    pairs = []
    for row in rows:
        point = row['forward'].get(horizon,{})
        values = [point.get(k) for k in ('stock','benchmark','excess')]
        if (not point.get('day') or not row['end']<point['day']<=data.get('exitThrough',data['marketDay'])
                or not all(type(x) in (float,int) and isfinite(x) for x in values)
                or not isclose(values[0]-values[1],values[2],abs_tol=1e-10)):
            continue
        pairs.append((values[2],row['name'],row['end'],point['day']))
    if not pairs:
        return f'退出后 {horizon} 日没有可核对的配对，待核 {len(rows)} 笔。'
    mean = fmean(p[0] for p in pairs)
    value,name,start,end = min(pairs) if mean>=0 else max(pairs)
    return (f'退出后 {horizon} 日相对沪深 300 全收益平均超额 {mean:+.2%}，'
            f'{len(pairs)} 笔配对，跑赢 {sum(p[0]>0 for p in pairs)} 笔，待核 {len(rows)-len(pairs)} 笔。'
            f'{"最低" if mean>=0 else "最高"}为{name}，{start} 至 {end}，{value:+.2%}。历史回放，未验证止盈效果。')


def answer(data, request, preferences):
    q = request['question'].strip()
    page = request['page']
    events = data.get('events',{})
    if re.search('盲评|模型缺答|模型评分', q):
        details = ''
        if 'forwardCounts' in data:
            counts = '、'.join(f'{k} 日 {v} 题' for k,v in data['forwardCounts'].items())
            details = f"缺 {data['missingAnswers']} 份逐题答复。{counts}。每期满 20 题再评。"
        return dict(text=f"无人作答 {data['unanswered']} 题，事前可评 {data['scored']} 题。"+details,
                    source='盲评归档 · '+events.get('model',data['marketDay']),objects=[])
    if re.search('缺档|过期报价|轮巡覆盖',q):
        detail = data.get('gapDetail')
        text = (f"不可用报价共 {data['gaps']} 点，重点 {detail['focus']}，轮巡 {detail['rotation']}。" if detail
                else f"仅有过期报价计数 {data['gaps']}，缺少分项明细。")
        return dict(text=text+('本批核验报警。' if data.get('alert') else ''),
                    source='行情巡检 · '+events.get('gap',data['marketDay']),objects=[])
    rows = data['summary']
    names = {v[0]: k for k, v in rows.items()}
    symbols = {k[2:]: k for k in rows}
    codes = re.findall(r'(?<!\d)\d{6}(?!\d)', q)
    if any(x not in symbols for x in codes):
        return dict(text='未收录该代码，请重新指定。', objects=[], source=page)
    hits = [(q.index(x), symbols[x]) for x in codes]
    hits.extend((q.index(n), k) for n,k in names.items() if n and n in q)
    explicit = list(dict.fromkeys(k for _,k in sorted(hits)))
    selected = request.get('selected')
    previous = [k for k in request.get('previous', []) if k in rows]
    objects = explicit or ([selected] if selected in rows else previous)
    pair = request.get('pair', [])
    if re.search('前者|后者|第一只|第二只', q):
        pair = explicit if len(explicit)==2 else pair
        if len(pair)!=2 or not all(k in rows for k in pair):
            return dict(text='请先指定要比较的两只股票。', objects=[], source=page)
        objects = [pair[int(bool(re.search('后者|第二只', q)))]]
    elif re.search('比较|对比|相比|哪只', q) and len(objects)==1 and len(previous)==1 and objects!=previous:
        objects = previous + objects
    if not explicit and re.search('持仓|账户|样例甲|计划|提醒|余单|可用现金|成交了|撤单|回撤|可卖|冻结|还剩多少股', q):
        objects = []
    if '偏好' in q or '记忆' in q or '我的规则' in q:
        return dict(text='、'.join(preferences) or '暂无启用的偏好。', objects=[], source='已确认记忆')
    if re.search('退出后|卖出后|止盈后|卖飞',q):
        periods = re.findall(r'(\d+|[一二三四五六七八九十]+)\s*(?:个)?(?:交易)?[日天]',q)
        horizon = {'一':'1','三':'3','五':'5','二十':'20','六十':'60'}.get(periods[0],periods[0]) if periods else ''
        if re.search('全部|所有|总体|整体',q) and not explicit:
            objects = []
        if len(periods)!=1 or horizon not in ('1','3','5','20','60') or re.search('周|个月|分钟',q):
            text = '请指定一个已有期限，退出后 1、3、5、20 或 60 个交易日。'
        elif not objects and not re.search('全部|所有|总体|整体',q) and not re.match('(?:请问|请查|研究)?(?:退出后|卖出后|止盈后|卖飞)',q):
            text = '请指定归档股票名称或六位代码。'
        else:
            text = ('、'.join(rows[k][0] for k in objects) if objects else '全部样例')+'。'+exit_review(data,horizon,objects)
        return dict(text=text,objects=objects,source='退出归档 · '+events.get('study',data['marketDay']))
    if re.search('明天|明日|预测|推荐|该不该|能不能买|能不能卖|目标价|未来|实时|今天|今日',q) and objects:
        return dict(text='本页只能核对归档收盘数据，无法核实实时行情、预测或交易判断。',source=page,objects=objects)
    if objects:
        day = data['marketDay']
        source = f'{page} · {day} 收盘归档'
        desc = []
        for k in objects:
            name, sector, pct, flow = rows[k]
            value = '待核' if flow is None else f'{flow/10000:,.0f} 万元'
            text = f'{name} {k[2:]} · {sector or "行业待核"}，涨跌 {pct:.2f}%，净额 {value}。'
            if re.search('昨天|昨日|理由|依据|为什么', q):
                labels = dict(short='短线强势', pull='回调与突破', trend='趋势', value='价值')
                text += '归档分组为' + '、'.join(labels[g] for g,v in data['groups'].items() if k in v) + '。'
            if re.search('风险|缺|公告', q):
                text += '行业含回退数据，公告仅抽查，缺项不能推定为无风险。'
            desc.append(text)
        if len(objects)==2:
            i = 3 if '净额' in q or '资金' in q else 2
            a, b = [rows[k][i] for k in objects]
            if a is not None and b is not None:
                metric = '净额' if i==3 else '涨幅'
                desc.insert(0, f'{metric}相同。' if a==b else f'{rows[objects[int(b>a)]][0]}的{metric}更高。')
        return dict(text='\n'.join(desc), objects=objects, source=source)
    if re.search('它|这只|前者|后者|哪只|换成|对比|比较', q):
        return dict(text='请提供股票名称或六位代码。', objects=[], source=page)
    cards = data['cards'][:request['index']+1]
    if request.get('delay'):
        cards = cards[:3] + [data['delayed'][request['delay']]]
    c = cards[-1]
    if re.search('昨天|昨日|昨晚', q):
        cards = [v for v in cards if v['at'][:10] < c['at'][:10]]
        if not cards:
            return dict(text='没有更早的计划。', source=page, objects=[])
        c = cards[-1]
    source = f"{page} · {c['code']} · {c['at'].replace('T',' ')} 第 {c['version']} 版 · 账本 {c['ledger']}"
    text = f"{c['reason']}。下次核对 {c['check']}。"
    if re.search('提醒|变化|失效|越界|10:13', q):
        text = '；'.join(f"{v['at'][11:16]} 第 {v['version']} 版 {v['price']/1000:.2f} 元，{v['reason']}"
                         for v in cards if v['at'][11:16] in ('10:00','10:13') or v is c)
    elif '缺' in q or '风险' in q:
        text = '，'.join(data['blocked'])
    elif re.search('持仓|账户|成交|可卖|余单|撤单|现金|冻结|占用|还剩多少股', q):
        text = (f"已确认持仓 {c['positions'].get(c['code'],0)} 股，可卖 {c['sellable'].get(c['code'],0)} 股，"
                f"余单 {c.get('remaining',0)} 股，委托占用 {c['reserved']/100:.2f} 元，可用现金 {c['available']/100:.2f} 元。")
    elif '回撤' in q:
        text = f"回撤 {c['drawdown']:.3%}，{c['valuation']['risk']}。"
    elif not re.search('计划|依据|为什么|理由|原因|复查|下一步|样例甲', q):
        text = '本机可核对计划、持仓、提醒变化和个股收盘记录。请说明想核对哪一项。'
    return dict(text=text, source=source, objects=[])
