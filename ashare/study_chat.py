"""收盘问答。公开行情可嵌入离线页，个人上下文只交给调用方持有。"""
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
from uuid import uuid4

import numpy as np
import pandas as pd

from . import board, exchange_calendar, flow_audit, paths, sources


def _snapshot(day):
    """仅取指定交易日收盘，未核实的资金不参与比较。"""
    when = date.fromisoformat(day)
    if str(when) != day:
        raise ValueError('请使用 YYYY-MM-DD')
    result = dict(day=day, summary=f'{day} 无可核收盘行情。', rows=[], gaps=[], sources=[])
    folder = paths.day_dir(day)
    if exchange_calendar.is_session(when) is False:
        result['gaps'].append(f'{day} 休市。')
        return result
    if not (folder/'market.csv').is_file():
        result['gaps'].append(f'{day} 缺收盘档，不能用午间或其他日期替代。')
        return result
    batch = flow_audit.inspect(day, 0).close
    if not batch.quotes_ok or not {'close', 'volume'} <= set(batch.rows):
        result['gaps'].append(f'{day} {batch.issue or "收盘价或成交量缺列"}。')
        return result
    try:
        label = sources.saved_source(folder, batch.rows)
    except (OSError, ValueError):
        label = sources.SOURCE_PENDING
    quote = '本机行情' if not sources.source_kind(label) else label.split(' + ')[0]
    if batch.issue:
        result['gaps'].append(f'{day} {batch.issue}，资金净额待核。')
    result['sources'].append(f'daily/{day}/market.csv · {quote}收盘')
    if not batch.issue:
        result['sources'].append(f'daily/{day}/source.txt、summary.json · {batch.source}个股资金')
    values = batch.rows[['close', 'volume', 'pct']].apply(pd.to_numeric, errors='coerce')
    valid = np.isfinite(values).all(axis=1) & values.close.gt(0) & values.volume.gt(0)
    if not valid.all():
        result['gaps'].append(f'{int((~valid).sum())} 只报价或成交量无效，未纳入。')
    missing = 0
    for code, close, _, pct in values[valid].itertuples():
        name = board.clean_name(batch.rows.at[code, 'name'])
        net = batch.rows.at[code, 'net_main']
        if batch.issue or pd.isna(net):
            net = None
            flow = '资金净额待核'
            missing += 1
        else:
            net = float(net)
            flow = f'{batch.source}净额 {net/10000:+,.2f} 万元'
        price = f'{quote}收盘 {close:.2f} 元，涨跌 {pct:+.2f}%'
        result['rows'].append(dict(code=code, name=name, title=f'{name} {code[2:]}', price=price, flow=flow,
                                   close=float(close), pct=float(pct), net=net))
    count = len(result['rows'])
    if count:
        result['summary'] = (f'{day} 主板收盘可查 {count} 只，资金净额可核 {count-missing} 只。'
                             '可按名称或代码对比同日涨跌和资金，净额缺失不作零。')
    if missing and not batch.issue:
        result['gaps'].append(f'{missing} 只净额缺失或未通过成交额核对。')
    return result


def _present(report, priority=''):
    for row in report['rows']:
        price, flow = row.pop('price'), row.pop('flow')
        detail = (flow, price) if priority == '资金优先' else (price, flow)
        row['detail'] = f"{report['day']} · {'，'.join(detail)}。"
    return report


def build(day: str) -> dict:
    return _present(_snapshot(day))


_DATE = re.compile(r'(?<!\d)(?:(\d{4})[-年/])?(\d{1,2})[-月/](\d{1,2})日?(?!\d)|'
                   r'今天|今日|昨天|昨日|前天|上一交易日|上个交易日|上周[一二三四五六日天]')
_CODE = re.compile(r'(?:sh|sz)?\d{6,}', re.I)
_WORDS = re.compile(r'说错了|更正为|改成|请问|请查|帮我|看一下|看看|换成|换到|改看|再看|比较|对比|相比|哪只|谁|'
                    r'更[强高多]|最[高多]|怎么样|如何|多少|资金|主力|净额|净流入|涨跌幅?|涨幅|跌幅|走势|收盘价?|价格|股价|行情|'
                    r'前者|后者|第[一二三四五六七八九]只|两只|这只|它们|[和与跟比那它的呢吗了是看查，,、。？?\s]')


def _target(question, anchor, previous):
    matches = list(_DATE.finditer(question))
    if len(matches) > 1:
        raise ValueError('一次只能核对一个收盘日。')
    if not matches:
        return previous, question
    match = matches[0]
    word = match[0]
    if match[2]:
        try:
            target = date(int(match[1] or anchor.year), int(match[2]), int(match[3]))
        except ValueError:
            raise ValueError('请核对所问日期。') from None
    elif word.startswith('上周'):
        weekday = '一二三四五六日'.index(word[-1].replace('天', '日'))
        target = anchor - timedelta(days=anchor.weekday()+7-weekday)
    elif word.endswith('交易日'):
        target = anchor - timedelta(days=1)
        while exchange_calendar.is_session(target) is False:
            target -= timedelta(days=1)
        if exchange_calendar.is_session(target) is None:
            raise ValueError('上一交易日缺交易日历，无法确认。')
    else:
        target = anchor - timedelta(days={'昨天': 1, '昨日': 1, '前天': 2}.get(word, 0))
    if target > anchor:
        raise ValueError(f'{target} 晚于回看日 {anchor}。')
    return target, _DATE.sub(' ', question)


def _subjects(text, rows, previous, pair):
    tokens = []
    for match in _CODE.finditer(text):
        token = match[0].lower()
        code = token if token[:2] in ('sh', 'sz') else ('sh' if token.startswith('6') else 'sz') + token
        if code not in rows:
            raise ValueError('所问日期无此代码，请核对市场和六位代码。')
        tokens.append((match.start(), code))
    rest = text
    names = sorted((r for r in rows.values() if r['name'] in text), key=lambda r: -len(r['name']))
    for row in names:
        name = row['name']
        if name in rest:
            if sum(r['name'] == name for r in names) != 1:
                raise ValueError('证券名称不唯一，请使用六位代码。')
            tokens.append((rest.index(name), row['code']))
            rest = rest.replace(name, ' '*len(name))
    rest = _CODE.sub(' ', rest)
    explicit = list(dict.fromkeys(code for _, code in sorted(tokens)))
    if _WORDS.sub('', rest) or (not explicit and re.search('换成|换到|改看|再看', rest)):
        raise ValueError('请指定证券完整名称或六位代码，仅可查收盘价、涨跌和资金。')
    refs = re.findall('前者|后者|第[一二三四五六七八九]只', rest)
    if refs:
        group = explicit or pair
        selected = []
        for ref in refs:
            if ref in ('前者', '后者'):
                if len(group) != 2:
                    raise ValueError('前者和后者仅适用于两只证券，请按名称或序号指定。')
                index = int(ref == '后者')
            else:
                index = '一二三四五六七八九'.index(ref[1])
            if index >= len(group) or group[index] not in rows:
                raise ValueError('该序号没有可核对的证券。')
            selected.append(group[index])
        return list(dict.fromkeys(selected)), group
    if len(explicit) == 1 and re.search('和它|跟它|它和|它跟|对比|比较|相比', rest):
        if len(previous) != 1 or previous == explicit:
            raise ValueError('请明确另一个比较对象。')
        explicit = explicit + previous if re.search('和它|跟它', rest) else previous + explicit
    objects = explicit or (pair if '它们' in rest else previous)
    if len(objects) > 1 and re.search('它(?!们)|这只', rest) and not explicit:
        raise ValueError('请明确所指证券的名称或序号。')
    if ('两只' in rest and len(objects) != 2) or (len(objects) < 2 and re.search('哪只|谁|它们|对比|比较|相比', rest)):
        raise ValueError('请明确比较对象。')
    if not objects or not all(code in rows for code in objects):
        raise ValueError('请指定该日有收盘档的证券名称或六位代码。')
    if explicit:
        pair = explicit if len(explicit) >= 2 else []
    return objects, pair


def _comparison(rows, field):
    label = {'net': '资金净额', 'pct': '涨跌幅', 'close': '收盘价'}[field]
    if any(r[field] is None for r in rows):
        return f'{label}有缺项，无法全组比较。'
    high = max(r[field] for r in rows)
    leaders = [r['name'] for r in rows if r[field] == high]
    if len(leaders) == len(rows):
        return f'{label}相同。'
    suffix = '（均为净流出）' if field == 'net' and high < 0 else ''
    return '、'.join(leaders) + label + ('并列最高' if len(leaders) > 1 else '最高') + suffix + '。'


_BJ = timezone(timedelta(hours=8))


def _stamp(value):
    """本机无时区的输入按北京时间解释，带时区的统一转为北京时间。"""
    if isinstance(value, str) and len(value) > 10:
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        raise ValueError('请明确日期和时间。')
    return (value.astimezone(_BJ) if value.tzinfo else value.replace(tzinfo=_BJ)).isoformat(timespec='microseconds')


class Chat:
    """按指定日回看。可选本机目录只保存本人确认的展示偏好和结构化反馈。"""

    def __init__(self, day: str, *, profile_dir: Path | None = None):
        self.anchor = date.fromisoformat(day)
        self._file = profile_dir/'study-chat-priority.txt' if profile_dir is not None else None
        self._feedback = profile_dir/'study-chat-feedback.json' if profile_dir is not None else None
        self._records = {}
        self.pending = self._confirmed = ''
        self._reset()

    @property
    def confirmed(self):
        if self._file is None:
            return self._confirmed
        try:
            value = self._file.read_text(encoding='utf-8')
        except FileNotFoundError:
            return ''
        return value if value in ('资金优先', '价格优先') else ''

    def _reset(self):
        self.day = self.anchor
        self.objects, self.pair, self.topic = [], [], ''
        self.metric = 'pct'

    def _save(self, value):
        if self._file is None:
            self._confirmed = value
        elif value:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            self._file.write_text(value, encoding='utf-8')
        else:
            self._file.unlink(missing_ok=True)

    def prefer(self, value: str):
        """新增或更正后停用旧偏好，待本人确认新内容。"""
        if value not in ('资金优先', '价格优先'):
            raise ValueError('可选择资金优先或价格优先。')
        self._save('')
        self.pending = value

    def confirm(self, value: str):
        if not value or value != self.pending:
            raise ValueError('请本人核对当前待确认的偏好。')
        self._save(value)
        self.pending = ''

    def records(self):
        """只读本模块的确认记录，未反馈的机会没有对应记录。"""
        if self._feedback is None:
            return {key: row.copy() for key, row in self._records.items()}
        try:
            return json.loads(self._feedback.read_bytes())
        except FileNotFoundError:
            return {}

    def _store_records(self, records):
        if self._feedback is None:
            self._records = records
        elif records:
            self._feedback.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._feedback.with_suffix('.tmp')
            tmp.write_text(json.dumps(records, ensure_ascii=False), encoding='utf-8')
            tmp.replace(self._feedback)
        else:
            self._feedback.unlink(missing_ok=True)

    def confirm_feedback(self, status, *, at, until, confirmed=False, code='', opportunity='', correct=None):
        """显式确认或纠错。忙闲可限定到单次机会，放弃必须绑定证券及机会编号。"""
        if confirmed is not True or status not in ('忙碌', '有空', '主动放弃'):
            raise ValueError('仅记录本人明确确认的忙碌、有空或主动放弃。')
        if (not isinstance(code, str) or not isinstance(opportunity, str) or
                bool(code) != bool(opportunity) or (status == '主动放弃' and not code) or
                code and (not board.is_main(code) or not re.fullmatch(r'[\w.:-]{1,100}', opportunity))):
            raise ValueError('单次反馈需要主板证券代码和对应的机会编号。')
        start, end = _stamp(at), _stamp(until)
        if end <= start:
            raise ValueError('临时反馈的到期时刻须晚于确认时刻。')
        records = self.records()
        key = correct if correct is not None else uuid4().hex
        if correct is not None and key not in records:
            raise ValueError('待更正的反馈不存在。')
        records[key] = dict(status=status, at=start, until=end, code=code, opportunity=opportunity,
                            source='本人确认', revision=records.get(key, {}).get('revision', 0)+1)
        self._store_records(records)
        return key

    def forget_feedback(self, key):
        records = self.records()
        if key not in records:
            raise ValueError('待遗忘的反馈不存在。')
        del records[key]
        self._store_records(records)

    @staticmethod
    def _state(records, now, code, opportunity):
        availability, decision = None, None
        for key, row in records.items():
            if row.get('source') != '本人确认':
                continue
            if row['code'] and (row['code'], row['opportunity']) != (code, opportunity):
                continue
            if not row['at'] <= now < row['until']:
                continue
            if row['status'] == '主动放弃':
                decision = dict(row, id=key)
            elif not availability or (row['at'], bool(row['code'])) >= (availability['at'], bool(availability['code'])):
                availability = dict(row, id=key)
        available = availability['status'] if availability else '未反馈'
        priority, reminder = {
            '未反馈': ('沿用原排序，原因未知', '沿用原提醒设置'),
            '忙碌': ('优先复核持仓风险和少盯盘事项', '普通机会待恢复后汇总'),
            '有空': ('优先复核未处理事项及当前机会', '汇总期间变化，遵守免打扰'),
        }[available]
        if decision:
            priority, reminder = '仅排除本次机会', '本次机会不重复提醒，保留风险复核'
        evidence = [r for r in (availability, decision) if r]
        detail = '、'.join(f"本人确认{r['status']}（至北京时间 {r['until'][:19].replace('T', ' ')}）" for r in evidence) or '未反馈'
        return dict(availability=available, decision='主动放弃' if decision else '未反馈', trade='未知',
                    priority=priority, reminder=reminder, records=evidence,
                    summary=f'{detail}。{priority}。{reminder}。成交状态未知。')

    def feedback_at(self, at, *, code='', opportunity=''):
        """分开判断当前可用时间和本次机会的决定，任何反馈都不能证明已成交。"""
        return self._state(self.records(), _stamp(at), code, opportunity)

    def review(self, opportunities, *, at):
        """按调用方已核实的风险、盯盘需求及待办标记排列个人复核顺序，保留原市场次序供查证。"""
        now, records = _stamp(at), self.records()
        queue, skipped = [], []
        for rank, item in enumerate(opportunities, 1):
            state = self._state(records, now, item['code'], item['opportunity'])
            row = dict(item, original_rank=rank, feedback=state, reminder=state['reminder'])
            if item.get('holding_risk') is True:
                row['reminder'] = '保留持仓风险复核，遵守免打扰'
                level = 0
            elif state['decision'] == '主动放弃':
                skipped.append(row)
                continue
            elif state['availability'] == '忙碌':
                level = 1 if item.get('low_attention') is True else 3
            elif state['availability'] == '有空' and item.get('pending') is True:
                level = 1
            else:
                level = 2
            queue.append((level, row))
        return dict(queue=[row for _, row in sorted(queue, key=lambda pair: pair[0])], skipped=skipped)

    def forget(self):
        self._save('')
        self._store_records({})
        self.pending = ''
        self._reset()

    def ask(self, question: str, *, at=None, opportunity='') -> dict:
        target = self.day
        try:
            if not question.strip():
                raise ValueError('请填写问题。')
            target, text = _target(question, self.anchor, self.day)
            if at is not None:
                stamp = _stamp(at)
                if stamp[:10] != str(target) or stamp[11:16] < '15:00':
                    raise ValueError('个人反馈与收盘回放须同日，盘中不能预览当日收盘。')
            report = _snapshot(str(target))
            if not report['rows']:
                self._reset()
                return report
            rows = {row['code']: row for row in report['rows']}
            objects, pair = _subjects(text, rows, self.objects, self.pair)
        except ValueError as exc:
            self._reset()
            return dict(day=str(target), summary='本次未引用行情。', rows=[], gaps=[str(exc)], sources=[])
        self.day, self.objects, self.pair = target, objects, pair
        money = re.search('资金|净额|主力|净流入', text)
        price = re.search('价格|股价|涨|跌|收盘|走势|谁更强', text)
        if money:
            self.topic = '资金优先'
            self.metric = 'net'
        elif price:
            self.topic = '价格优先'
            self.metric = 'close' if re.search('价格|股价|收盘价', text) else 'pct'
        elif _CODE.search(text) or any(rows[c]['name'] in text for c in objects):
            self.topic = ''
            self.metric = 'pct'
        report['rows'] = [rows[c] for c in objects]
        report['summary'] = f'{target} 收盘 · ' + '、'.join(r['title'] for r in report['rows'])
        priority = self.topic or self.confirmed
        if not self.topic and priority:
            report['summary'] += f' · 本人已确认偏好「{priority}」'
        if len(objects) > 1:
            report['summary'] += '。' + _comparison(report['rows'], self.metric)
            if not self.topic:
                report['summary'] += _comparison(report['rows'], 'net')
            elif money and price:
                field = 'close' if re.search('价格|股价|收盘价', text) else 'pct'
                report['summary'] += _comparison(report['rows'], field)
        _present(report, priority)
        if at is not None:
            records = self.records()
            for row in report['rows']:
                state = self._state(records, stamp, row['code'], opportunity)
                row['detail'] += ' ' + state['summary']
        return report
