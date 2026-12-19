"""按北京时间日终回看本机近七日公告，保留原文和更正线索。"""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
import json
import re

from . import assets, board, decision_auto, decision_feed, paths


_REVISION = re.compile(r'更正|补充公告|修订[版本稿]|修订后|更新[版本稿]|修正公告|撤回|取消公告|修订说明')
_ORDER = re.compile(r'框架协议|意向性?协议|中标|订单|合同|供货|战略合作|补充协议|降价|调价|履约')
_STAGES = (('澄清', '澄清|辟谣|传闻'), ('终止', '终止|解除合同|取消|撤销'),
           ('条款变更', '降价|调价|价格调整|变更|补充协议|延期|展期'), ('修订', _REVISION),
           ('履约进展', '回款|交付|履约|验收'), ('框架意向', '框架|意向|战略合作'),
           ('中标', '中标'), ('合同', '合同|订单|供货'))


def _batches(end, gaps):
    # 同日问答留档可能早于被覆盖的决策档。跨日补录只从实际写入时刻可见。
    batches = []
    for folder in ('decision', 'dialogue/events'):
        for path in sorted((paths.DATA / folder).glob('????-??-??.json')):
            day = path.stem
            if day > str(end):
                continue
            try:
                date.fromisoformat(day)
                feed = json.loads(path.read_bytes())
            except FileNotFoundError:
                continue
            except (ValueError, OSError):
                gaps.append(f'{folder}/{day}.json 无法读取。')
                continue
            at = decision_feed.batch_time(feed.get('updated')) if isinstance(feed, dict) else None
            if not at or feed.get('day') != day or str(at.date()) < day or not isinstance(feed.get('news'), dict):
                gaps.append(f'{folder}/{day}.json 日期或公告清单未核。')
                continue
            if at.date() <= end:
                batches.append((at, folder, feed))
    return sorted(batches, key=lambda b: b[0])


def _link(source, code, published, url):
    if not isinstance(url, str):
        return ''
    link = url.split('#')[0].split('?')[0]
    pattern = (rf'https://static\.cninfo\.com\.cn/finalpage/{published}/[0-9]+\.[Pp][Dd][Ff]'
               if source == '巨潮' else rf'https://data\.eastmoney\.com/notices/detail/{code[2:]}/AN[0-9]+\.html')
    return link if re.fullmatch(pattern, link) else ''


def _review(title):
    if _REVISION.search(title):
        return '版本待核', '对照前稿、变更范围和金额，原判断待复核'
    if any(t in title for t in ('澄清', '传闻', '媒体报道', '辟谣')):
        return '传闻待核', '逐项核对回应和未回应内容，不能据标题认定传闻或风险解除'
    if any(t in title for t in (*decision_auto.EVENTS, '异常波动', '交易异动', '预减', '终止', '取消',
                                '诉讼', '问询', '停牌', '解禁', '解除限售', '延期', '降价', '解除合同')):
        return '风险待核', '核对涉及主体、影响范围、期限和后续处置'
    if any(t in title for t in ('补助', '补贴', '政策')):
        return '受益待核', '核对适用资格、到账金额、入账期间和持续性'
    if any(t in title for t in ('框架协议', '意向协议', '意向性协议', '战略合作')):
        return '框架待核', '核对约束力及履约范围，意向和框架上限不计订单或收入'
    if any(t in title for t in ('变更', '调价', '价格调整', '补充协议')) and _ORDER.search(title):
        return '条款待核', '核对原合同、适用数量、生效日、毛利和账期，变更金额不重复累计'
    if any(t in title for t in ('中标', '订单', '合同', '供货')):
        return '受益待核', '核对合同约束、履约、收入占比、利润与回款'
    return '原文待核', '仅见公告标题，经营影响待核'


def _subject(title):
    # 只关联明确标有版本的同题稿，保留报告期、债券期次等区别。
    return re.sub(r'[（(]?(?:第[一二三四五六七八九十0-9]+次)?(?:更正后|修订版|修订稿|修订后|更新版|更新稿)[）)]?$', '', title)


def _matter(name):
    # 只把明确编号或项目名相同的稿件列为可能同一事项。泛称不能证明同一订单。
    number = re.search(r'(合同|订单|项目)(?:编号|号)[：:]?([A-Za-z0-9][A-Za-z0-9_/-]*)', name)
    if number:
        return number[1] + '号' + number[2]
    project = re.search(r'([^《》“”关于，。的]{1,36}项目)(?:[（(]?(第[一二三四五六七八九十0-9]+期)[）)]?)?', name)
    if project:
        subject = re.sub(r'^(?:(?:全资|控股)?子公司|签署|签订|与|就|拟|中标|公司)+', '', project[1])
        if subject not in ('项目', '重大项目', '某项目', '该项目'):
            return subject + (project[2] or '')
    return ''


def _track(records):
    groups = defaultdict(list)
    followups = []
    for item in records:
        name = item['name']
        subject = _matter(name)
        stage = next((label for label, pattern in _STAGES if re.search(pattern, name)), '')
        if not stage:
            continue
        if not _ORDER.search(name):
            if subject:
                followups.append((item, subject, stage))
            continue
        item['stage'] = stage
        groups[item['code'], subject].append(item)
    for item, subject, stage in followups:
        key = item['code'], subject
        if key in groups:
            item['stage'] = stage
            groups[key].append(item)

    chains = 0
    for (_, subject), docs in groups.items():
        if not any(r['current'] for r in docs):
            continue
        if len(docs) == 1:
            docs[0]['trail'] = f"{docs[0]['stage']}线索，未核实对应订单及新增收入。"
            continue
        docs.sort(key=lambda r: (r['published'], r['seen_at']))
        chains += 1
        label = f'{subject}疑似同一事项' if subject else '同公司线索，缺唯一标识，不能认定同一订单'
        stages = ' → '.join(f"{r['published']} {r['stage']}" for r in docs) if subject else ''
        for i, row in enumerate(docs, 1):
            row['related'] = True
            row['trail'] = (f"{label}（{i}/{len(docs)}）。{stages or row['stage']}。核对签约主体、产品、期限和履约范围，"
                            '框架上限、子公司合同和修订金额不累加，澄清范围待核。')
            if subject:
                row['chain'] = [r['url'] for r in docs if 'url' in r]
    return chains


def _disclosure_example(day, sources):
    """本地年报正文与发行人公告摘录单列回看，不计入当日公告量。"""
    path = paths.DATA / 'review/links-1213/reading/600519.txt'
    try:
        if datetime.fromtimestamp(path.stat().st_mtime, decision_feed.BJ).date().isoformat() > day:
            return []
        pages = path.read_text('utf-8-sig').split('\f')
    except (ValueError, OSError):
        return []
    if len(pages) < 81 or '贵州茅台酒股份有限公司2025年年度报告' not in ''.join(pages[0].split()):
        return []
    code = 'sh600519'
    company = json.loads(assets.text('company.json'))[code]
    visible = [r for r in company['records'] if r['published'] <= day]
    report = next((r for r in visible if r['type'] == '财报' and r['period'] == '2025-12-31'), None)
    if not report:
        return []
    sources.extend(['review/links-1213/reading/600519.txt · 年报第 2、81 页',
                    'ashare/assets/company.json · 贵州茅台按披露日回看，摘录非逐字引文'])
    rows = []
    text = ''.join(pages[80].split())
    excerpt = re.search(r'本公司将产品按照合同约定[^。]+。本公司在与客户签订合同[^。]+确认为合同负债。', text)
    if excerpt:
        rows.append(dict(code=code, title='历史原文 · 贵州茅台的订单与收入确认', url=report['url'],
                         detail=f"{report['published']} 年报第 81 页『{excerpt[0]}』仅说明该公司确认口径。"))
    proposal = re.search(r'2025年年度利润分配拟向全体股东每股派发现金红利[0-9.]+元（含税）', ''.join(pages[1].split()))
    versions = sorted((r for r in visible if r['type'] == '分红' and r['period'] == report['period']),
                      key=lambda r: r['version'])
    prior = None
    for r in versions:
        amount = f"末期每股 {r['final']} 元"
        if prior is not None:
            amount = f"前稿 {prior} 元 → {amount}" if prior != r['final'] else f'{amount}，沿用前稿'
        detail = f"{r['published']} · {r['ref']}摘录。{amount}。{r['note']}同一笔分红不累加。"
        if proposal and r.get('extra') == report['url']:
            detail += f'同日年报第 2 页『{proposal[0]}』。'
        rows.append(dict(code=code, title=f"历史对照 · 贵州茅台 2025 年度分红 · {r['stage']}",
                         detail=detail, url=r['url']))
        prior = r['final']
    return rows


def _documents(day, batches):
    """只在传入的可见批次内关联同题公告和修订稿。"""
    start = str(date.fromisoformat(day) - timedelta(days=6))
    covered, incomplete = set(), set()
    by_url, by_title = {}, defaultdict(list)
    records = []
    invalid = 0
    for at, folder, feed in batches:
        stamp = at.strftime('%Y-%m-%d %H:%M')
        current = feed['day'] == day
        complete = feed.get('start') == start and not any('公告' in str(s) for s in (feed.get('failures') or []))
        for code, group in feed['news'].items():
            if not board.is_main(code):
                continue
            if (not isinstance(group, dict) or group.get('code', code) != code
                    or group.get('source') not in ('巨潮', '东财')
                    or not isinstance(group.get('rows'), list)):
                if current:
                    incomplete.add(code)
                continue
            source = group['source']
            if current:
                covered.add(code)
                if not complete or group.get('complete') is False:
                    incomplete.add(code)
            for row in group['rows']:
                try:
                    published = date.fromisoformat(row['day']).isoformat()
                except (TypeError, KeyError, ValueError):
                    published = ''
                title = row.get('title') if isinstance(row, dict) else None
                if (not published or published > feed['day'] or row.get('code', code) != code
                        or not isinstance(title, str) or not title.strip()):
                    if current:
                        invalid += 1
                        incomplete.add(code)
                    continue
                if current and published < start:
                    incomplete.add(code)
                    invalid += 1
                    continue
                link = _link(source, code, published, row.get('url'))
                name = ''.join(title.split())
                key = code, published, name
                # 同源同题但原件编号不同，分别保留。跨站镜像优先链接巨潮原件。
                item = by_url.get((code, link)) if link else None
                if item and item['name'] != name and (_REVISION.search(name) or _REVISION.search(item['name'])):
                    item = None
                if not item:
                    item = next((r for r in by_title[key] if not link or not r.get('url')
                                 or r['source'] != source), None)
                if not item:
                    item = dict(code=code, title=title.strip(), published=published, seen=stamp, seen_at=at,
                                source=source, current=False, name=name)
                    records.append(item)
                    by_title[key].append(item)
                if link:
                    by_url[code, link] = item
                    if not item.get('url') or source == '巨潮':
                        item.update(url=link, source=source)
                if current:
                    item['current'] = True

    records.sort(key=lambda r: (r['published'], r['seen_at'], bool(_REVISION.search(r['name']))))
    chains = _track(records)
    versions = defaultdict(list)
    for item in records:
        name = item.pop('name')
        history = versions[item['code'], _subject(name)]
        category, check = _review(name)
        if category == '版本待核' and history:
            previous = history[-1]
            item['previous'] = {k: previous[k] for k in ('title', 'published', 'seen', 'url') if k in previous}
            check += f"。同题前稿《{previous['title']}》于 {previous['published']} 披露，正文差异待核"
            if item['current'] or item.get('related'):
                for prior in history:
                    prior['related'] = True
            previous['category'] = '版本待核'
            previous['detail'] = (f"版本待核 · {previous['published']} 披露 · 档案首见 {previous['seen']}。"
                                  f"后续《{item['title']}》于 {item['published']} 披露，先核对新稿。")
            if 'previous' in previous:
                previous['detail'] += f"同题前稿《{previous['previous']['title']}》，正文差异待核。"
        elif category == '版本待核':
            check += '。未定位同题前稿，变更内容未知'
        history.append(item)
        origin = item['source'] if item.get('url') else '缺可信原文链接'
        item.update(category=category, detail=f"{category} · {item['published']} 披露 · 档案首见 {item['seen']}"
                    f"（{origin}）。{check}。")

    return records, covered, incomplete, invalid, chains


def build(day: str) -> dict:
    gaps = []
    batches = _batches(date.fromisoformat(day), gaps)
    if not any(feed['day'] == day for _, _, feed in batches):
        gaps.append('缺当日可见公告档，历史记录不能代替当日查询。')
        return dict(summary=f'{day} 公告覆盖待核。', rows=[], gaps=gaps, sources=[],
                    documents=None, possibleDuplicates=None)
    sources = [f"{folder}/{feed['day']}.json · 北京时间 {at:%Y-%m-%d %H:%M}" for at, folder, feed in batches]
    records, covered, incomplete, invalid, chains = _documents(day, batches)
    rows, related = [], []
    for item in records:
        if item.pop('current'):
            rows.append(item)
        elif item.get('related'):
            item['title'] = '历史关联 · ' + item['title']
            related.append(item)
        else:
            continue
        item['detail'] += item.pop('trail', '')
    rows.sort(key=lambda r: (r['seen_at'], r['published']), reverse=True)
    for row in rows + related:
        del row['seen_at']
    rows.sort(key=lambda r: (not r.get('related'), r['category'] == '原文待核'))
    if incomplete or not covered:
        gaps.append(f'当日清单覆盖待核 {len(incomplete)} 只，异常条目 {invalid} 条。' if incomplete else '当日无可核查询范围。')
    missing = sum('url' not in row for row in rows)
    if missing:
        gaps.append(f'{missing} 条缺可信原文链接。')
    gaps.append('仅覆盖本机查询范围。档案首见为北京时间，实际公开时刻未核，不能倒推盘中已知。')
    gaps.append('当日清单仅有标题和链接，公告份数不等于订单数。签约主体、产品、期限、履约范围或修订条款不全时不累计金额，不推定受益。')
    gaps.append('降价前后销量、成本、毛利、盈亏平衡量与回款账期需原文核实。传闻及独立来源待核。')
    counts = Counter(r['category'] for r in rows)
    summary = (f'近七日查询 {len(covered)} 只，公告去重后 {len(rows)} 条。'
               f"风险待核 {counts['风险待核']} 条，受益待核 {counts['受益待核']} 条，版本待核 {counts['版本待核']} 条。")
    if chains:
        summary += f'疑似重复或关联 {chains} 组，金额暂停合计。'
    if not rows:
        summary = '当日公告覆盖待核。' if incomplete or not covered else f'已查 {len(covered)} 只，近七日范围内未见公告。'
    examples = _disclosure_example(day, sources) if rows else []
    if related or examples:
        summary += f'另列历史关联 {len(related)} 份、原文及摘录回看 {len(examples)} 份。'
    return dict(summary=summary, rows=rows + related + examples, gaps=gaps, sources=sources,
                documents=len(rows), possibleDuplicates=chains)
