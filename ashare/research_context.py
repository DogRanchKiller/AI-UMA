"""研究页的事后补证。按北京时间截断，离线展示只从已存原件重算。"""
import hashlib
import html
import json
import re
from datetime import date, datetime, time, timedelta

import requests

from . import exchange_calendar, overseas, paths


_NBS = 'https://www.stats.gov.cn/sj/zxfb/'
_SHIBOR = 'https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/shibor/shibor.json'
_SHIBOR_HISTORY = 'https://www.chinamoney.com.cn/ags/ms/cm-u-bk-shibor/ShiborChrt?lang=CN'
_TOPICS = {'PMI': '中国采购经理指数运行情况', 'CPI': '居民消费价格',
           'PPI': '工业生产者出厂价格', '工业': '规模以上工业增加值'}
_ERRORS = (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError)


def _reports(raw, day):
    previous = day.replace(day=1) - timedelta(days=1)
    links = re.findall(r'''href=["']\./(\d{6}/t(\d{8})_\d+\.html)["'][^>]*title=["']([^"']+)''',
                       raw.decode('utf-8'))
    found = {}
    for path, stamp, title in sorted(set(links), reverse=True):
        if stamp > day.strftime('%Y%m%d') or not path.startswith(stamp[:6]):
            continue
        for key, topic in _TOPICS.items():
            for period in ((day, previous) if key == 'PMI' else (previous,)):
                if title.startswith(f'{period.year}年{period.month}月' + ('份' if key != 'PMI' else '') + topic):
                    found.setdefault(key, (path, title, period))
    return found


def _report(raw, key, report, cutoff):
    path, title, period = report
    page = raw.decode('utf-8')
    if f'<meta name="ArticleTitle" content="{title}">' not in page:
        raise ValueError('统计局标题不符')
    stamp = re.search(r'<meta name="PubDate" content="([^"]+)"', page)[1]
    published = datetime.strptime(stamp, '%Y/%m/%d %H:%M').replace(tzinfo=overseas._BJ)
    if published > cutoff or not path.startswith(published.strftime('%Y%m/t%Y%m%d_')):
        raise ValueError('统计局发布时间不符')
    text = re.sub(r'\s+', '', html.unescape(re.sub('<[^>]*>', '', page)))
    month = rf'(?<!\d){period.month}月份'

    def change(label):
        direction, number = re.search(label + r'(增长|下降|上涨)(\d+(?:\.\d+)?%)', text).groups()
        return ('-' if direction == '下降' else '+') + number

    if key == 'PMI':
        section = text.split('表1中国制造业PMI')[0]
        pmi = re.search(month + r'，制造业采购经理指数（PMI）为(\d+(?:\.\d+)?)%', section)[1]
        orders = re.search(r'新订单指数为(\d+(?:\.\d+)?)%', section)[1]
        detail = f'制造业 PMI {pmi}，新订单指数 {orders}（50 为荣枯线）'
    elif key == '工业':
        total = change(month + '，规模以上工业增加值同比实际')
        count, up = re.search(month + r'，(\d+)个大类行业中有(\d+)个行业增加值保持同比增长', text).groups()
        detail = f'规上工业增加值同比 {total}，{count} 个大类中 {up} 个增长'
        for label, sector in [('计算机、通信和其他电子设备制造业', '计算机通信电子设备'), ('汽车制造业', '汽车制造')]:
            if re.search(label + '(增长|下降)', text):
                detail += f'，{sector} {change(label)}'
    else:
        total = change(f'{period.year}年{month}，全国{_TOPICS[key]}同比')
        detail = f'{key} 同比 {total}'
        if key == 'PPI':
            detail += '，工业生产者购进价格同比 ' + change('工业生产者购进价格同比')
    return f'国家统计局 {published:%m-%d} 发布 · {period:%Y-%m} {detail}。'


def _rate(raw, cutoff):
    data = json.loads(raw)
    stamp = datetime.strptime(data['data']['showDateCN'], '%Y-%m-%d %H:%M').replace(tzinfo=overseas._BJ)
    if data['head']['rep_code'] != '200' or stamp.date() != cutoff.date() or stamp > cutoff:
        raise ValueError('Shibor 日期不符')
    rates = []
    for code, label in [('O/N', '隔夜'), ('1W', '一周')]:
        value, = [row['shibor'] for row in data['records'] if row['termCode'] == code]
        if not re.fullmatch(r'\d+\.\d+', value):
            raise ValueError('Shibor 报价无效')
        rates.append(f'{label} {value}%')
    return f'中国货币网 {stamp:%m-%d %H:%M} · Shibor ' + '，'.join(rates) + '。'


def _history_rate(raw, day):
    package = json.loads(raw)
    data = package['data']
    columns = data['columns']
    if (package['head']['rep_code'] != '200' or columns[0] != 'date'
            or len(set(columns)) != len(columns) or columns[6:] != [g['gid'] for g in data['graphs']]):
        raise ValueError('Shibor 历史表头不符')
    row, = [line.split(',') for line in data['csv'].splitlines() if line.startswith(f'{day},')]
    if len(row) != len(columns):
        raise ValueError('Shibor 历史列数不符')
    rates = []
    for code, label in [('O/N', '隔夜'), ('1W', '一周')]:
        value = row[columns.index(code, 6)]
        if not re.fullmatch(r'\d+(?:\.\d{1,4})?', value):
            raise ValueError('Shibor 历史报价无效')
        rates.append(f'{label} {float(value):.4f}%')
    return f'中国货币网 {day:%m-%d} 历史报价 · Shibor ' + '，'.join(rates) + '。'


def _context(day, fetch):
    day = date.fromisoformat(str(day))
    now = overseas._now()
    if day > now.date() or not exchange_calendar.is_session(day):
        return []
    cutoff = min(now, datetime.combine(day, time.max, overseas._BJ))
    folder = paths.DATA / 'research-evidence' / str(day) / 'context'
    index = folder / 'index.json'
    sources = {}
    try:
        saved = json.loads(index.read_bytes())
        if saved['day'] == str(day) and isinstance(saved['sources'], dict):
            sources = saved['sources']
    except _ERRORS:
        pass
    if fetch:
        folder.mkdir(parents=True, exist_ok=True)
    elif not sources:
        return []

    def evidence(name, url):
        file = folder / name
        if name in sources:
            info = sources[name]
            raw = file.read_bytes()
            captured = datetime.fromisoformat(info['captured'])
            if (info['source'] != url or captured > overseas._now() or captured.astimezone(overseas._BJ).date() < day
                    or hashlib.sha256(raw).hexdigest() != info['sha256']):
                raise ValueError('原件或来源待核')
            return raw, min(captured, cutoff)
        if not fetch:
            raise ValueError('无原件')
        if url.startswith('overseas/'):
            raw = (paths.DATA / url).read_bytes()
        else:
            request = requests.post if url == _SHIBOR_HISTORY else requests.get
            response = request(url, timeout=(4, 8), allow_redirects=False)
            if response.status_code != 200:
                raise ValueError('来源不可用')
            raw = response.content
        captured = overseas._now()
        file.write_bytes(raw)
        sources[name] = dict(source=url, captured=captured.isoformat(), sha256=hashlib.sha256(raw).hexdigest())
        return raw, min(captured, cutoff)

    lines, gaps = [], []
    try:
        listing, _ = evidence('releases.html', _NBS)
        reports = _reports(listing, day)
    except _ERRORS:
        reports = {}
    else:
        # 月底上月 PMI 已滚出首页。次页只补缺项，离线回读仍核对同批原件。
        if len(reports) < len(_TOPICS) and b'createPageHTML(' in listing:
            try:
                earlier, _ = evidence('releases-2.html', _NBS + 'index_1.html')
                reports = _reports(earlier, day) | reports
            except _ERRORS:
                pass
    for key in _TOPICS:
        try:
            item = reports[key]
            raw, limit = evidence(item[0].split('/')[-1], _NBS + item[0])
            lines.append(_report(raw, key, item, limit))
        except _ERRORS:
            gaps.append(key)
    try:
        lines.append(_rate(*evidence('shibor.json', _SHIBOR)))
    except _ERRORS:
        # 历史表只有日期，不能据此断言今天某一时刻已经公布。
        if day < now.date():
            try:
                history, _ = evidence('shibor-history.json', _SHIBOR_HISTORY)
                lines.append(_history_rate(history, day))
            except _ERRORS:
                gaps.append('Shibor')
        else:
            gaps.append('Shibor')

    # 美东同日收盘在北京次日，不能混入当日。日韩按项目已有的报价延迟保守截断。
    us_day = overseas._weekday_before(day)
    for session, label, indices in [
        (us_day, '腾讯 · 美东收盘', [('us.INX', '标普500'), ('us.IXIC', '纳指')]),
        (day, 'Naver · 日韩收盘', [('.N225', '日经225'), ('KOSPI', '韩国综合')]),
        (day, '腾讯 · A 股收盘后', [('hkHSI', '恒指')]),
    ]:
        changes = []
        for symbol, name in indices:
            try:
                filename = symbol + '.csv'
                _, limit = evidence(filename, 'overseas/' + filename)
                bars = overseas._load(folder / filename, symbol, limit)
                previous = overseas._weekday_before(session)
                pct = (bars[session][1] / bars[previous][1] - 1) * 100
                changes.append(f'{name} {pct:+.2f}%')
            except overseas._DATA_ERRORS + (AttributeError,):
                gaps.append(name)
        if changes:
            lines.append(f'{session:%m-%d} {label} · ' + '，'.join(changes) + '。')
    if fetch:
        package = dict(day=str(day), sources=sources, gaps=gaps)
        temp = index.with_suffix('.tmp')
        temp.write_text(json.dumps(package, ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(index)
    if gaps:
        lines.append(f'{day:%m-%d} 待核 · ' + '、'.join(gaps) + '。')
    return [f'{day} 北京时间 · 事后补核公开资料，非当日研究记录。', *lines]


def collect(day) -> list[str]:
    return _context(day, True)


def read(day) -> list[str]:
    return _context(day, False)
