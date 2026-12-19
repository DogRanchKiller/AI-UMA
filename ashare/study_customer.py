"""共同客户核查。按研究日日终回看本机披露，虚拟组合单独演算。"""
from datetime import date, datetime
import hashlib
import json
from pathlib import Path
import re

from . import assets, decision_feed, paths, study_news


_READING = 'review/links-1213/reading'
_PREVIEW = 'preview/co-1213'
_R04 = 'acceptance/wealth/R04/2026-12-17'
_MARKETING = '贵州茅台集团营销有限公司'

# 逐页核对排版文本里的本期列。分母取同一报表的合并营业收入，金额沿用原表单位。
_SALES = (
    ('sh600519', '贵州茅台酒股份有限公司', '2025年年度报告', '1225114741', f'{_READING}/600519.txt',
     _MARKETING, '元', 168838102514.79, 6214681149.21,
     {9: '营业收入168,838,102,514.79', 11: '前五名客户销售额1,704,578.78万元，占年度销售总额10.10%',
      40: _MARKETING + '母公司的全销售商品销售商品销售价格与公司其他非关联经6,214,681,149.21',
      128: _MARKETING + '6,214,681,149.21'}, '前五名合占年度销售总额 10.10%。第 40、128 页重复披露，计一次。'),
    ('sh600519', '贵州茅台酒股份有限公司', '2026年半年度报告', '1225475868', f'{_PREVIEW}/1225475868.txt',
     _MARKETING, '元', 90703260964.48, 2524158546.84,
     {5: '营业收入90,703,260,964.48',
      17: _MARKETING + '母公司的全资子公司销售商品销售商品销售价格与公司其他非关联经销商的购货价格相同2,524,158,546.84',
      94: _MARKETING + '销售商品2,524,158,546.84'}, '第 17、94 页计一次。半年与全年分列，未核最终消费者。'),
    ('sh600031', '三一重工股份有限公司', '2025年年度报告', '1225061378', f'{_PREVIEW}/1225061378.txt',
     'Palfinger Sany Crane CIS', '千元', 89231023, 970656,
     {6: '营业收入89,231,023', 19: '前五名客户销售收入额429,403.63万元，占年度销售收入总额4.79%',
      208: '单位：千元币种：人民币关联方关联交易内容本期发生额上期发生额PalfingerSanyCraneCIS销售商品、材料970,656'},
     '前五名合占年度销售收入总额 4.79%，与具名交易可能重叠，不相加。'),
)


def _visible(path, end):
    return datetime.fromtimestamp(path.stat().st_mtime, decision_feed.BJ).date() <= end


def _pages(path, end, heading, excerpts):
    try:
        if not _visible(path, end):
            return False
        pages = path.read_text('utf-8-sig').split('\f')
        return (heading in ''.join(pages[0].split()) and
                all(n <= len(pages) and text in ''.join(pages[n - 1].split()) for n, text in excerpts.items()))
    except (OSError, ValueError):
        return False


def _sales(end, rows, gaps, sources):
    firms = json.loads(assets.text('company.json'))
    customers = set()
    for code, issuer, period, number, file, customer, unit, revenue, amount, excerpts, note in _SALES:
        report = next((r for r in firms[code]['records'] if r['type'] == '财报'
                       and Path(r['url']).stem == number and date.fromisoformat(r['published']) <= end), None)
        if not report:
            continue
        if (report['data']['revenue'] != revenue or
                not _pages(paths.DATA / file, end, issuer + period, excerpts)):
            gaps.append(f'{issuer}{period}原文、留档日或金额未核，未计收入占比。')
            continue
        sources.append(f"{file} · 第 {'、'.join(map(str, excerpts))} 页 · company.json 披露日 {report['published']}")
        customers.add(customer)
        rows.append(dict(code=code, title=f'{issuer} · {period}', detail=(
            f'向关联方{customer}销售 {amount:,} {unit}，除以同期营业收入 {revenue:,} {unit}约为 '
            f'{amount / revenue:.2%}。{note}若该客户削减采购且无替代，销售承压。')))
    return len(customers)


_QUARTERLY = {
    '1225642559': ('sh603232', '格尔软件股份有限公司', 3, '部分客户信息化投入节奏有所调整，项目验收与收入确认节奏相应放缓',
                   '验收放缓可能推迟收入，不能据此认定订单取消。'),
    '1225629207': ('sh603122', '合富（中国）医疗科技股份有限公司', 4, '客户以公立医院为主，受医保结算周期节奏影响回款存在时间性差异',
                   '指向回款时间，不能据此认定收入损失。'),
    '1225637302': ('sh600592', '福建龙溪轴承（集团）股份有限公司', 3, '公司为人形机器人客户提供配套产品',
                   '供货方向可核，未据此推断具体买方或新增订单。'),
}


def _quarterly(end, rows, gaps, sources):
    root = paths.DATA / _R04
    if end < date(2026, 12, 17):
        return
    try:
        manifest = root / 'originals.json'
        records = json.loads(manifest.read_bytes()) if _visible(manifest, end) else []
    except (OSError, ValueError):
        records = []
    checked = set()
    if not isinstance(records, list):
        records = []
    for record in records:
        if not isinstance(record, dict):
            continue
        at = decision_feed.batch_time(record.get('observed'))
        match = re.fullmatch(r'https://static\.cninfo\.com\.cn/finalpage/([0-9-]+)/([0-9]+)\.PDF', str(record.get('url')))
        if not at or at.date() > end or not match or match[2] not in _QUARTERLY or match[2] in checked:
            continue
        published, number = match.groups()
        code, issuer, page, excerpt, note = _QUARTERLY[number]
        pdf = root / 'public' / f'{number}.pdf'
        try:
            if (record.get('code') != code or date.fromisoformat(published) > at.date() or not _visible(pdf, end)
                    or hashlib.sha256(pdf.read_bytes()).hexdigest() != record.get('sha256')
                    or not _pages(pdf.with_suffix('.txt'), end, issuer + '2026年第三季度报告', {page: excerpt})):
                continue
        except (OSError, ValueError):
            continue
        checked.add(number)
        rows.append(dict(code=code, title=f'{issuer} · 2026 年三季报',
                         detail=f'原文“{excerpt}”。{note}单一客户名称与收入占比待核。'))
        sources.append(f'{_R04}/public/{number}.txt 第 {page} 页 · {published} 披露，{at:%m-%d %H:%M} 留档，'
                       'PDF 与 originals.json 摘要一致')
    if len(checked) < len(_QUARTERLY):
        gaps.append(f'三季报客户线索核到 {len(checked)}/{len(_QUARTERLY)} 份，缺档或未通过时点、主体、原件及摘录核对。')


def _scenario():
    # 各自独立假定价格跌幅，丙给出两档压力。相关候补和独立候补仅替换丙。
    rows = [dict(title='【虚拟情景】三个行业共用客户 X 的同一笔预算', detail=(
        '假设净值 4 万元，设备甲、软件乙、物流丙各 1 万元，现金 1 万元。对 X 销售占各自收入 30%、15%、未知。'
        '假设 X 的采购公告和两篇转载只算一条。延期影响交付、验收与回款，取消且无替单才假设对应业务流失。'
        '候补戊也依赖 X。独立对照丁假设合同、最终付款方和预算均与 X 无关，仍受市场波动影响。'))]
    for event, a, b, low, high, related, independent in (
            ('延期', 3, 2, 1, 4, 3, 1), ('取消', 8, 6, 4, 9, 7, 2)):
        base = (a + b) * 100
        minimum, maximum = base + low * 100, base + high * 100
        rows.append(dict(title=f'【虚拟情景】X {event} · 同时受压', detail=(
            f'另设股价跌幅甲 {a}%、乙 {b}%、丙 {low}%～{high}%，丙收入占比仍未知。'
            f'市值损失按各仓市值乘假设跌幅相加，共 {minimum:,}～{maximum:,} 元'
            f'（净值的 {minimum / 40000:.2%}～{maximum / 40000:.2%}）。'
            f'事前等额以戊替丙（跌 {related}%）损失 {base + related * 100:,} 元，'
            f'以丁替丙（跌 {independent}%）损失 {base + independent * 100:,} 元。'
            '仅比较静态组合，不假设事发后能卖出。')))
    return rows


def build(day: str) -> dict:
    end = date.fromisoformat(day)
    rows, gaps, sources = [], [], []
    news = study_news.build(day)
    count = news['documents']
    if count is None:
        coverage = '缺当日可见公告档。'
        gaps.append('历史原文不能补当日公告查询。')
    else:
        titles = [r for r in news['rows'][:count] if study_news._ORDER.search(r['title']) or '客户' in r['title']]
        coverage = f'近七日清单去重 {count} 份，合同、意向或客户标题 {len(titles)} 份。'
        gaps.extend(s for s in news['gaps'] if '覆盖待核' in s or '无可核查询范围' in s)
        sources.extend(s for s in news['sources'] if f'/{day}.json' in s)
        for item in titles:
            number = Path(item.get('url', '')).stem
            found = False
            if number.isdigit():
                for folder in (_PREVIEW, f'{_R04}/public'):
                    file = paths.DATA / folder / f'{number}.txt'
                    if file.is_file() and _visible(file, end):
                        sources.append(f'{folder}/{number}.txt')
                        found = True
            status = '缺可比巨潮原件编号'
            if number.isdigit():
                status = f'巨潮 {number} 有同编号文本，内容待核' if found else f'两处原文目录未匹配巨潮 {number} 文本'
            rows.append(dict(code=item['code'], title='标题线索 · ' + item['title'],
                             detail=f"{item['published']} 披露。{status}，不据标题确认买方、采购方向或金额。"))
    customers = _sales(end, rows, gaps, sources)
    _quarterly(end, rows, gaps, sources)
    gaps.extend(['只核本机选定披露，按北京时间日终截断。具名交易不代表全部客户或当前订单，行业不同也不能证明预算独立。',
                 '缺三家共同付款方、预算变动与替代方独立证据，真实组合损失待核。虚拟股价冲击为另设假设，未从收入占比推算。'])
    named = f'已核到 {customers} 家具名销售客户' if customers else '具名销售客户待核'
    summary = (f'{day} · {coverage}{named}，未证实跨行业共同客户。'
               '以下组合压力仅为虚拟情景。')
    return dict(summary=summary, rows=rows + _scenario(), gaps=gaps, sources=sources)
