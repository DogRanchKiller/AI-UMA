"""只投影本机研究结果，不嵌入原始请求、回执或交易账。"""
from datetime import date, timedelta
from html import escape
import json

from . import assets, paths, web
from .evo_store import AREAS, LIBRARIES


def _p(text, cls=''):
    return f'<p class="{cls}">{escape(str(text))}</p>'


def _details(title, body, group=''):
    return (f'<details data-kind="{escape(group)}"><summary>{escape(title)}</summary>'
            f'{body}</details>')


def _facts(book):
    if not book.reports:
        return []
    day = max(book.reports)
    report = book.reports[day]
    since = str(date.fromisoformat(day) - timedelta(days=29))
    recent = [e for e in book.log if since <= e['at'][:10] <= day]
    today = [e for e in recent if e['at'][:10] == day]
    calls = sum(e.get('via') == '已配置中转' for e in today)
    new = [v for v in book.versions.values() if v['registered'] == day]
    imported = sum(v['origin'] == '外部导入' for v in new)
    experiments = [v for v in new if v.get('lab')]
    work = (f"{day} 核对 {len(report['tasks'])} 项线索，新增 {len(new)} 个策略版本，其中外部提案 {imported} 个。"
            f"收到 {calls} 份有效中转模型答复。")
    if experiments:
        v = experiments[-1]
        work += f"最新实验为 {v['spec']['id']}「{v['spec']['name']}」，{v['lab']['detail'].split('。')[0]}。"
    elif today:
        work += '。'.join(a for a in today[-1]['actions'] if not a.startswith('登记 '))[:180]
    changes = [f"{e['at'][:10]} {a}" for e in recent for a in e['actions']
               if '→' in a or e['phase'] in ('版本管理', '课题结论', '独立复核')]
    qualified = sum(v['level'] == 6 for v in book.versions.values())
    done = sum(t['status'] in ('已验证', '已否定') for t in book.tasks.values())
    facts = [(['今天做了什么', '今天', '今日', '做了什么'],
              work),
             (['最近改善了什么', '最近', '改进', '改善', '变化', '一个月'],
              f'近 30 天共 {len(recent)} 次更新。' + ('。'.join(changes[-5:]) or '尚无已核实的晋退或课题结论。')),
             (['收益有没有提高', '收益', '表现', '赚钱', '实盘'],
              f'共 {qualified} 个正式研究版本，{len(report["selected"])} 个入选。缺少可归因的实盘对照，无法判断实际收益是否提高。'),
             (['还有哪些问题', '问题', '缺口', '任务'],
              f'已结题 {done} 项，待跟进 {len(book.queue())} 项。' + ' '.join(report['gaps'][:4])),
             (['市场环境', '市场', '情绪'], ' '.join(report['summary']) or '没有完整收盘资料。')]
    for v in reversed(book.versions.values()):
        s = v['spec']
        facts.append(([s['id'], s['name'], v['version']], f"{s['id']} {s['name']} · L{v['level']} · {v['reason']}。{s['reason']}"))
    facts.extend(([k], f'{k} · {v}') for k, v in report['scores'].items())
    facts.extend(([t['title']], f"{t['title']} · {t['detail']}（{t['source']}）")
                 for t in [*book.queue(), *reversed(book.cases.values())])
    return facts


def answer(book, question):
    q = question.strip().lower()
    facts = _facts(book)
    for keys, text in facts:
        if any(k.lower() in q for k in keys):
            return text
    return '\n'.join(text for _, text in facts if q and q in text.lower())[:1200] or '没有匹配的本机证据。'


def _metric(label, row):
    if not row or not row['n']:
        return _p(label + ' · 暂无样本')
    values = '，'.join(f'{title} {row[key]:+.2f}%' for key, title in (
        ('net', '净收益'), ('base', '原榜'), ('market', '主板'), ('stress', '三倍滑点'),
        ('drawdown', '最大回撤'), ('trimmed', '剔除最高 5% 盈利')) if row.get(key) is not None)
    if 'loss_streak' in row:
        values += f"，最长连亏 {row['loss_streak']} 期"
    return _p(f"{label} {row['n']} 期 · {row['start']} 至 {row['end']} · {values}")


def _version(v):
    s = v['spec']
    body = _p(v['reason']) + _p(s['reason'])
    body += _p(f"{v['origin']} · {v['owner']} · {v['at'][:19].replace('T', ' ')} · {v['version']} · 上版 {v['parent'] or '无'}", 'sub')
    if v.get('counter'):
        body += _p('反例与否定条件 · ' + v['counter'])
    body += _metric('历史', v.get('training_summary', v['history'])) + _metric('历史分段', v['holdout'])
    body += _metric('登记后独立验证', v.get('independent_summary')) + _metric('前向影子', v.get('summary'))
    if v['pending']:
        body += _p(f"{v['pending']['day']} 封存 {len(v['pending']['codes'])} 只，待结算。")
    if v.get('lab'):
        body += _p(v['lab']['title'] + ' · ' + v['lab']['detail']) + _p(v['lab']['source'], 'sub')
    for k, name in [('review', '独立复核'), ('opinion', '外部意见')]:
        r = v.get(k)
        if r:
            body += _p(f"{name} · {r['at']} {r['reviewer']} · {'通过' if r['passed'] else '有异议'} · {r['reason']}")
    if not v.get('review'):
        body += _p('尚无覆盖最新证据的独立复核。', 'sub')
    body += _p('适用环境 · ' + ('、'.join(v['environments']) or '待核') + '　风险组 · ' + ('、'.join(v['groups']) or '待核'))
    body += _p('规则 · ' + json.dumps(s['rule'], ensure_ascii=False), 'sub')
    body += ''.join(_p(g, 'sub') for g in v['gaps'])
    return _details(f"L{v['level']}　{s['id']} · {s['name']}　{v['version'][:6]}", body, f"L{v['level']}")


def _daily(book, facts):
    day = max(book.reports)
    r = book.reports[day]
    body = '<section class="panel"><div class="byline"><b>' + escape(day) + '</b>完整收盘 ' + escape(r['close'] or '待核') + '</div>'
    body += _p(' · '.join(r['tags']) or '市场环境待核', 'conclusion')
    body += _p(facts[0][1])
    if book.queue():
        task = book.queue()[0]
        body += _p(f"优先核查 · {task['title']}。{task['detail']}")
    body += _p(facts[2][1]) + _p(facts[1][1], 'sub')
    if r['selected']:
        body += _p('本次入选研究 · ' + '、'.join(book.versions[k]['spec']['name'] for k in r['selected']))
    body += _details('市场观察', ''.join(_p(s) for s in r['summary']) or _p('等待完整收盘。'))
    body += _details(f"资料缺口 · {len(r['gaps'])}", ''.join(_p(s) for s in r['gaps']))
    body += '</section><section class="panel"><h2>研究成绩单</h2>'
    for key, text in r['scores'].items():
        body += _details(key, _p(text))
    body += _details('模型任务与费用', ''.join(_p(' · '.join(f'{k} {v}' for k, v in item.items()))
                                         for item in r['models']) or _p('暂无凭证。'))
    body += '</section><section class="panel"><h2>运行记录</h2>'
    for e in reversed(book.log[-100:]):
        meta = f"{e.get('model', '本机程序')} · {e.get('seconds', '—')} 秒"
        if 'model' in e:
            meta += f" · {e.get('via', '未完成')} · 费用待核 · {e.get('version', '')}"
        body += _details(e['at'][:16].replace('T', ' ') + ' · ' + e['phase'], _p(meta, 'sub') + ''.join(_p(a) for a in e['actions']))
    for prior in sorted(book.reports, reverse=True)[1:31]:
        past = book.reports[prior]
        body += _details(prior + ' · 往期日报', ''.join(_p(text) for text in past['summary']) +
                         ''.join(_p(f'{k} · {v}') for k, v in past['scores'].items()) +
                         ''.join(_p(text, 'sub') for text in past['gaps']))
    return body + '</section>'


def _list(label, options, rows, hint=''):
    opts = ''.join(f'<option>{escape(k)}</option>' for k in options)
    return (f'<section class="panel" hidden><h2>{label}</h2>{_p(hint, "sub") if hint else ""}'
            f'<select aria-label="筛选{label}"><option value="">全部 · {len(rows)}</option>{opts}</select>'
            + ''.join(rows) + '<p class="sub" role="status"' + (' hidden' if rows else '') + '>暂无对应记录。</p></section>')


def page(book):
    body = '''<main class="wrap research study evolution">
<header class="top"><h1>AI 进化中心</h1><a href="专项研究.html">返回专项研究</a></header>'''
    if book.reports:
        facts = _facts(book)
        body += '''<div id="dates" role="group" aria-label="进化栏目"><button aria-pressed="true">日报</button><button aria-pressed="false">任务</button><button aria-pressed="false">策略</button><button aria-pressed="false">档案</button></div>
<form id="evo-ask" autocomplete="off"><input aria-label="查询本机证据" placeholder="问问研究记录，或输入策略编号" required><button>查询</button></form>
<div id="evo-keys">''' + ''.join(f'<button>{keys[0]}</button>' for keys, _ in facts[:3]) + '</div><p id="evo-answer" role="status"></p>'
        body += '<div id="journal">' + _daily(book, facts) + '</div>'
        tasks = book.queue() + [t for t in book.tasks.values() if t['status'] in ('已验证', '已否定')]
        rows = []
        for t in tasks:
            area = AREAS[t['area']-1]
            info = _p(t['detail']) + _p(f"{t['first']} 至 {t['last']} · 出现 {t['days']} 天 · {t['source']} · {t['id']}", 'sub')
            info += ''.join(_p(h['at'][:10] + ' · ' + h['note']) for h in t['history'])
            rows.append(_details(f"P{t['priority']}　{area} · {t['title']}　{t['status']}", info, area))
        body += _list('研究任务', AREAS, rows)
        body += _list('策略版本', sorted({f"L{v['level']}" for v in book.versions.values()}),
                      [_version(v) for v in reversed(book.versions.values())],
                      '历史分段仅作探索。历史、登记后独立验证、前向影子各需 60、20、20 期。各段净收益需为正且超过两个对照，压力收益为正，最大回撤不超过 10%。L6 仅代表正式研究资格。')
        body += _list('经验档案', LIBRARIES, [_details(f"{c['kind']} · {c['title']}", _p(c['detail']) +
                      _p(c['day'] + ' · ' + c['source'], 'sub'), c['kind']) for c in reversed(book.cases.values())])
        body += '<script id="evo-data" type="application/json">' + web._json(facts) + '</script>'
    else:
        body += _p('尚无研究日报。运行本机进化研究后可查看记录。', 'panel')
    return web._doc('AI 进化中心', web.nav('') + body + '</main>', assets.text('evolution.js'),
                    assets.text('research.css') + assets.text('study.css') + assets.text('evolution.css'))


def write(book):
    from .daily import _write_text
    if not paths.private_jobs():
        raise ValueError('未启用本机研究')
    _write_text(page(book), paths.REPORTS / 'AI进化中心.html')
