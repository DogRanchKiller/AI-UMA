"""按证券和日期只读核对本地试验档。行情是事后观测，财务按当日日初截断。"""
import argparse
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

import pandas as pd

from . import board, exchange_calendar


_DATA = Path(__file__).resolve().parents[1] / 'data'
_V2_DAY = '2026-12-16'
_V2 = '4122e178414dbcef6898e9c6307d7dbc92f34d39bb11b0dfc5b4bab7f3db12e1'
_PRECISION = '55b65f8dce9a26ca3a615e08314b7cea9d983d1d2a47c2bdba546a14d97e0493'
_OHLC = ('open', 'high', 'low', 'close')


def _optional(gaps, label, read, *args):
    try:
        return read(*args)
    except (FileNotFoundError, ModuleNotFoundError) as exc:
        gaps.append(f'{label}缺模块 {exc.name}' if isinstance(exc, ModuleNotFoundError) else f'{label}缺归档文件')
        return None


def _recent(code, day):
    from .finance_reader import read_range

    frame = read_range(day, day, _DATA / 'reader-test/versions.json')
    selected = frame.loc[frame.code.eq(code)]
    if selected.empty:
        return None
    row, = selected.to_dict('records')
    if row['date'] != day:
        raise ValueError('近期档证券日期不符')
    return row


def _long(code, day, gaps):
    from .finance_long import history

    frame = history(code, day, day, verified_calendar=True)
    if frame.empty:
        gaps.append('多年档有当日市场记录但缺该股' if day in frame.attrs['sessions'] else '多年档无当日市场记录')
        return None
    row, = frame.to_dict('records')
    if row['date'] != day or row['code'] != code or not row['identity_ok']:
        raise ValueError('多年档证券日期或交易身份冲突')
    row['sha256'] = frame.attrs['sha256']['bars']
    return row


def _precision(row):
    path = _DATA / 'precision-test' / f'{_PRECISION}.parquet'
    if path.resolve() != path:
        raise ValueError('精度旁证路径异常')
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != _PRECISION:
        raise ValueError('精度旁证 SHA-256 不符')
    # 同一份已核字节，只对照报告原行；不可用屏蔽冲突后的展示值做连接。
    fields = {k: row[k] for k in (*_OHLC, 'preclose', 'volume_shares', 'price_basis', 'source', 'revision')}
    fields.update(day=row['date'], code=row['code'], volume_lots=row['volume'], amount_yuan=row['amount'],
                  bars_adj=row['adj'])
    found = pd.read_parquet(BytesIO(raw), engine='pyarrow',
                            filters=[('day', '=', row['date']), ('code', '=', row['code'])],
                            columns=[*fields, 'issues', 'verified_by', 'exact_shares', 'exact_fen'])
    if len(found) != 1 or any(found.at[0, k] != v for k, v in fields.items()):
        raise ValueError('精度旁证证券日、修订或报告原值不符')
    evidence = found.iloc[0]
    if evidence.issues:
        return dict(issues=evidence.issues.split('|'))
    if evidence.verified_by not in ('csv', 'study') or pd.isna(evidence.exact_shares) or pd.isna(evidence.exact_fen):
        raise ValueError('精度旁证来源或股分值不全')
    return dict(basis='事后旁证', sha256=_PRECISION, verified_by=evidence.verified_by,
                exact_shares=int(evidence.exact_shares), exact_fen=int(evidence.exact_fen))


def _rounding(reported, study):
    """整数股或分对照：从研究档向整手或整元舍入，半单位另列。"""
    if reported == study:
        return 'equal'
    whole, remainder = divmod(study, 100)
    if remainder == 50:
        if reported == (whole + 1) * 100:
            return 'half_up_even' if whole % 2 else 'half_up'
        if reported == whole * 100 and whole % 2 == 0:
            return 'half_down_even'
        return 'unexplained'
    return 'nearest' if reported == (whole + (remainder > 50)) * 100 else 'unexplained'


def _snapshot_precision(row, study):
    if (row['code'], row['date']) != (study['code'], study['date']) or row['source_day'] != row['date']:
        raise ValueError('快照与研究档证券日冲突')
    if not study['identity_ok'] or study['tradestatus'] != 1:
        return dict(issues=['study_not_traded'])
    if any(pd.isna(row[k]) or row[k] != study[k] for k in (*_OHLC, 'preclose')):
        return dict(issues=['study_price_mismatch'])
    values = []
    for item in (row, study):
        if any(pd.isna(item[k]) for k in ('volume_shares', 'amount')):
            return dict(issues=['missing_units'])
        shares = Decimal(str(item['volume_shares']))
        fen = Decimal(str(item['amount'])) * 100
        if any(not n.is_finite() or n <= 0 or n != n.to_integral_value() for n in (shares, fen)):
            return dict(issues=['invalid_units'])
        values.append((int(shares), int(fen)))
    (shares, fen), (study_shares, study_fen) = values
    if pd.isna(row['volume']) or Decimal(str(row['volume'])) * 100 != shares:
        raise ValueError('快照手数与股数不符')
    volume_check = _rounding(shares, study_shares)
    amount_check = _rounding(fen, study_fen)
    return dict(basis='事后旁证，仅核舍入能否复现',
                snapshot=dict(source=row['source'], quote_batch=row['quote_batch'], sha256=row['market_sha256'],
                              shares=shares, fen=fen),
                study=dict(source='daily_bs.parquet', sha256=study['sha256'], shares=study_shares, fen=study_fen),
                volume_check=volume_check, amount_check=amount_check,
                explainable='unexplained' not in (volume_check, amount_check))


def _slot_1500(code, day, gaps):
    from .finance_intraday import minute_quality

    data = minute_quality(day, 'slots', code=code)
    if (data['code'], data['day'], data['channel'], data['provider']) != (code, day, 'slots', '腾讯'):
        raise ValueError('固定通道证券日或来源不符')
    points = [p for p in data['points'] if p['minute'] == '15:00']
    if not points or points[0]['issues']:
        gaps.append('固定通道缺有效 15:00 报价')
        return None
    point, = points
    return dict(basis='固定通道累计报价，非收盘日档', source=data['provider'], channel='slots',
                price_yuan=point['price'], volume_lots=point['volume'], amount_yuan=point['amount'],
                quote_at=point['quote_at'], collected_at=point['collected_at'],
                file=point['file'], sha256=point['sha256'])


def _cash_dividend(code, day, gaps):
    from .finance_dividends import events

    rows = events(code=code, start=day, end=day)
    if rows.empty:
        gaps.append('未查到同日除息旁证，现金未知')
        return None
    event, = rows.to_dict('records')
    if (event['code'], event['ex_date'], rows.attrs['unit']) != (code, day, 'CNY/share before tax'):
        raise ValueError('除息证券日或单位不符')
    return dict(basis='同日除息事后旁证，不裁决昨收', source=rows.attrs['source'], ex_date=day,
                cash=event['cash'], cash_text=event['cash_text'], unit=rows.attrs['unit'],
                sha256_csv=rows.attrs['sha256_csv'], available_at=rows.attrs['available_at'])


def _financial(code, day):
    from .finance_fundamentals import HISTORY, as_of

    columns = ['code', 'period', 'published', 'observed_on', 'snapshot_id', 'revision']
    history = pd.read_parquet(HISTORY, filters=[('code', '=', code)], columns=columns)
    visible = as_of(history, day)
    result = dict(source='BaoStock', visible=False, report=None)
    if not visible.empty:
        row, = visible.to_dict('records')
        cutoff = pd.Timestamp(day)
        if row['code'] != code or not row['period'] <= row['published'] <= row['observed_on'] < cutoff:
            raise ValueError('财务证券或可见日期冲突')
        result.update(visible=True, report=dict(period=str(row['period'].date()),
                      published=str(row['published'].date()), observed_on=str(row['observed_on'].date()),
                      snapshot_id=row['snapshot_id'], revision=row['revision']))
    return result


def _comparison(row, net, gaps):
    from .finance_db import read_batch

    if not (_DATA / 'db-test/catalog/current.json').is_file():
        gaps.append('缺 V2 试验库指针')
        return None
    batch = read_batch(_V2)
    day, code = row['date'], row['code']
    # read_batch 已核对登记、清单和原件；再将该批次绑定到当前行情版本。
    manifest = _DATA / 'finance-local/batches' / _V2 / 'manifest.json'
    raw = manifest.read_bytes()
    if sha256(raw).hexdigest() != batch['manifest_sha256']:
        raise ValueError('V2 清单摘要冲突')
    identity = json.loads(raw)['identity']
    if (batch['batch_id'] != _V2 or batch['day'] != day or identity['day'] != day
            or identity['inputs']['market']['sha256'] != row['market_sha256']
            or row['flow_source'] != 'sina' or identity['flow_evidence']['flow_source'] != '新浪'):
        raise ValueError('V2 日期、原件摘要或资金来源冲突')
    data = batch['data']
    check, = (r for r in data['checks'] if r['code'] == code)
    flows = [r for r in data['flows'] if r['code'] == code]
    if check['day'] != day or any(r['day'] != day or r['source_day'] not in (None, day) for r in flows):
        raise ValueError('V2 对照日期冲突')
    sina, = (r for r in flows if r['source'] == 'sina')
    if (sina['source_day'] != day or sina['net_main_yuan'] != net or sina['status'] != row['flow_status']
            or check['sina_flow_status'] != sina['status']):
        raise ValueError('V2 新浪与当日快照净额或状态冲突')
    if not check['flow_usable']:
        gaps.append('V2 缺有效资金配对')
        return None
    rank, = (r for r in flows if r['source'] == 'tencent_rank')
    other = rank['net_main_yuan']
    if net is None or other is None or rank['status'] != 'ok' or check['tencent_flow_status'] != 'ok':
        raise ValueError('V2 可比资金与来源状态冲突')
    direction = 'zero' if not net or not other else 'same' if (net > 0) == (other > 0) else 'opposite'
    if check['flow_comparison'] != direction:
        raise ValueError('V2 资金方向与净额冲突')
    return dict(batch=_V2, basis='事后批次对照，腾讯榜单无逐行日期', sina_yuan=net,
                tencent_rank_yuan=other, direction=check['flow_comparison'],
                requested_at=rank['request_started_at'])


def _segments(row, net, gaps):
    from . import flow_audit
    from .finance_evidence import read_market, _facts
    from .finance_sessions import read_session, read_splits

    day, code = row['date'], row['code']
    base = _DATA / 'sessions-test/archive' / day
    versions = [p for p in base.glob('*') if re.fullmatch('[0-9a-f]{64}', p.name)]
    if not versions:
        gaps.append('缺当日跨时段归档')
        return None
    if len(versions) != 1:
        raise ValueError('当日有多份跨时段修订，无法唯一对齐')
    path, = versions
    rev = path.name
    close = read_session(day, rev, 'market').set_index('code')
    meta = json.loads((path / 'manifest.json').read_bytes())
    inputs = meta['identity']['inputs']
    summary = meta['identity']['summary']
    source = {'sina': '新浪', 'eastmoney': '东财'}[row['flow_source']]
    if (inputs['market.csv'] != row['market_sha256'] or inputs['source.txt'] != row['source_sha256']
            or summary['day'] != day or summary.get('flow_source', source) != source
            or close.at[code, 'csv_sha256'] != row['market_sha256'] or close.at[code, 'flow_source'] != source
            or close.at[code, 'close'] != row['close'] or close.at[code, 'net_main'] != net):
        raise ValueError('跨时段收盘原件、摘要、来源或数值冲突')
    if 'midday' not in meta['tables']:
        gaps.append('午间档：' + meta['gaps']['midday'])
        return None
    noon = read_session(day, rev, 'midday').set_index('code')
    dated = 'trade_date' in noon and noon.date_basis.eq('trade_date').all()
    if not dated and 'midday.sha256' not in inputs:
        gaps.append('午间无日期摘要，不拆分')
        return None
    stamp = f"{day} {inputs['midday.csv']}".encode()
    if (('midday.sha256' in inputs and sha256(stamp).hexdigest() != inputs['midday.sha256'])
            or (not dated and not noon.date_basis.eq('midday.sha256').all())
            or not noon.csv_sha256.isin([inputs['midday.csv']]).all()):
        raise ValueError('午间日期或原件摘要冲突')
    if not noon.flow_source.isin([source]).all():
        gaps.append('午间与收盘不同源或来源缺失，不拆分')
        return None
    split = read_splits(day, rev).loc[code]
    if split.status != 'ok':
        gaps.append('分段未通过：' + split.status)
        return None
    # 再用已有问答行和个股分段核对这一只，不加载正式日档。
    market = read_market(day, row['revision']).loc[[code]]
    facts = _facts(day, market, flow_audit.Batch(source, noon.loc[[code]]))
    am, pm, issue = facts['web_stock'][code]
    if issue:
        gaps.append(issue)
        return None
    if (facts['dialogue'][code] != [row['close'], row['snapshot_pct'], net]
            or am != split.net_am or pm != round(float(split.net_pm), 2)):
        raise ValueError('问答、个股和时段档结果冲突')
    return dict(revision=rev, source=source, date_basis=noon.at[code, 'date_basis'], am_yuan=am, pm_yuan=pm,
                **{k: None if pd.isna(split[k]) else float(split[k])
                   for k in ('pm_per_minute', 'pm_share', 'pm_price_pct')})


def lookup(code: str, day: str) -> dict:
    code = code.lower()
    if re.fullmatch('[0-9]{6}', code):
        code = ('sh' if code.startswith('6') else 'sz') + code
    when = date.fromisoformat(day)
    if not code.isascii() or not board.is_main(code) or when.isoformat() != day:
        raise ValueError('请使用沪深主板代码与 YYYY-MM-DD 日期')
    gaps = []
    recent = long = None
    if '2026-11-16' <= day <= _V2_DAY and exchange_calendar.is_session(when):
        recent = _optional(gaps, '近期行情', _recent, code, day)
    if '2018-01-02' <= day <= '2026-12-11':
        long = _optional(gaps, '多年行情', _long, code, day, gaps)
    if recent and long and any(recent[k] != long[k] for k in _OHLC):
        raise ValueError('近期档和多年档同日开高低收不符')
    status = None
    if long:
        status = dict(source='daily_bs + daily_identity', trading=bool(long['tradestatus']), is_st=bool(long['isST']))
    else:
        gaps.append('无当日多年档交易状态和 ST 凭据')
    price = flow = split = comparison = precision = None
    row = recent or long
    if row:
        price = {k: None if pd.isna(row[k]) else row[k] for k in (*_OHLC, 'preclose')}
        price.update(source=row.get('source', 'daily_bs.parquet'), revision=row.get('revision'),
                     quote_batch=row.get('quote_batch'), name=row.get('name'), name_eligible=row.get('eligible'))
        if recent and recent['layer'] == 'bars':
            precision = _optional(gaps, '精度旁证', _precision, recent)
        elif recent and long and recent['layer'] == 'market' and '2026-12-04' <= day <= '2026-12-11':
            precision = _snapshot_precision(recent, long)
        if recent and long and pd.notna(long['preclose']) and price['preclose'] is not None and (
                price['preclose'] != long['preclose']):
            price['preclose_conflict'] = {recent['source']: recent['preclose'], 'daily_bs.parquet': long['preclose']}
            price['preclose'] = None
            gaps.append('近期档和多年档昨收冲突，可用昨收留空')
        elif precision and 'study_preclose' in precision.get('issues', []):
            price['preclose'] = None
            gaps.append('精度旁证提示昨收冲突，可用昨收留空')
    else:
        gaps.append('无该证券当日行情，未跨日补齐')
    if recent and recent['layer'] == 'market' and recent['eligible'] is True:
        net = None if pd.isna(recent['net_main']) else recent['net_main']
        if ((net is not None) != (recent['flow_status'] == 'ok') or
                (net is not None and recent['flow_source'] not in ('sina', 'eastmoney'))):
            raise ValueError('快照净额与资金来源或状态冲突')
        flow = dict(source=recent['flow_source'], status=recent['flow_status'], net_yuan=net)
        if net is not None:
            split = _optional(gaps, '分段', _segments, recent, net, gaps)
        else:
            gaps.append('收盘净额不可用，未拆分')
        if day == _V2_DAY:
            comparison = _optional(gaps, 'V2', _comparison, recent, net, gaps)
    else:
        gaps.append('无当日合资格收盘快照，资金和分段留空')
    if day != _V2_DAY:
        gaps.append('当日无 V2 多源对照')
    financial = _optional(gaps, '财务', _financial, code, day)
    if financial and not financial['visible']:
        gaps.append('日初无满足披露、观察和 365 天条件的财报')
    slot_1500 = cash_dividend = None
    if recent is None and day in ('2026-12-14', '2026-12-15', '2026-12-16'):
        slot_1500 = _optional(gaps, '固定通道', _slot_1500, code, day, gaps)
    if price and 'preclose_conflict' in price:
        cash_dividend = _optional(gaps, '现金除息', _cash_dividend, code, day, gaps)
    return dict(code=code, day=day, basis='事后不复权行情，历史可见时刻未知', price=price,
                status=status, precision=precision, flow=flow, split=split, comparison=comparison,
                financial=financial, slot_1500=slot_1500, cash_dividend=cash_dividend, gaps=gaps)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, epilog='交易及 ST 状态仅为多年档原报标记，不证明上市资格。')
    parser.add_argument('code', help='如 600000 或 sh600000')
    parser.add_argument('day', help='YYYY-MM-DD')
    args = parser.parse_args()
    try:
        print(json.dumps(lookup(args.code, args.day), ensure_ascii=False, allow_nan=False, indent=2))
    except (KeyError, ValueError, OSError) as exc:
        parser.error(f'查询失败：{exc}')
