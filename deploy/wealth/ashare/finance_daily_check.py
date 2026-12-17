"""直接核对公开日档。只取截至指定时段的输入，不创建归档、不切换生产目录。"""
from collections import Counter
from hashlib import sha256
import json

import pandas as pd

from . import board, finance_auction, finance_sessions as sessions, flow_audit, sources


def _snapshot(day, slot, key, result):
    folder = sessions._DAILY / day
    issues = result['issues']
    info = result[key] = dict(day=day, rows=None, date_basis=None, source_label=None)
    name = slot + '.csv'
    names = [name]
    if slot == 'market':
        names.extend(['source.txt', 'summary.json'])
        if (folder / 'rebuild_snapshot.pending').exists():
            issues.append(key + ':pending_rebuild')
    elif slot == 'midday':
        names.extend(['midday_source.txt', 'midday.sha256'])
    else:
        # 只看发布标记是否存在，绝不读取名单内容。
        marker = folder / 'auction_picks.csv'
        info['marker'] = marker.resolve() == marker and marker.is_file()
        if not info['marker']:
            issues.append('auction:missing_marker')

    files, hashes = {}, {}
    for filename in names:
        path = folder / filename
        try:
            if path.resolve() != path:
                issues.append(f'{key}:linked:{filename}')
                continue
            files[filename] = path.read_bytes()
        except FileNotFoundError:
            issues.append(f'{key}:missing:{filename}')
            continue
        except OSError:
            issues.append(f'{key}:unreadable:{filename}')
            continue
        hashes[filename] = result['files'][f'{day}/{filename}'] = sha256(files[filename]).hexdigest()
    if len(files) != len(names) or key + ':pending_rebuild' in issues:
        return None

    try:
        summary = json.loads(files.get('summary.json', b'{}'))
        if slot == 'market':
            if not isinstance(summary, dict) or summary.get('day') != day:
                issues.append(key + ':summary_day')
                return None
            if summary.get('partial_snapshot') or '快照只取到' in str(summary.get('source')):
                issues.append(key + ':partial_snapshot')
                return None
        identity = dict(day=day, inputs=hashes, summary=summary)
        frame, meta = sessions._snapshot(slot, files, identity, sessions._revision(identity))
        info.update(meta)
        if slot != 'auction' and not meta['source_label']:
            issues.append(key + ':unknown_source')
            return None
        # 原读取链路独立解析，逐字段对照，不向 paths.DAILY 写入临时绑定。
        original = sources.saved_table(folder / name, require_date=slot == 'market')
        info['raw_equal'] = frame[meta['columns']].equals(original)
        if not info['raw_equal']:
            issues.append(key + ':raw_diff')
            return None
        if slot != 'auction':
            eligible = frame.loc[frame.name.fillna('').map(board.tradable_name)]
            kind = sources.source_kind(meta['source_label'])
            net = sources.flow_values(eligible, kind)
            amount = pd.to_numeric(eligible.amount, errors='coerce').replace(float('inf'), float('nan'))
            usable = amount.gt(0) & net.abs().le(amount)
            info.update(eligible=len(eligible), missing_net=int(net.isna().sum()),
                        usable_net=int(usable.sum()), exceeds_amount=int(net.abs().gt(amount).sum()))
            if not info['usable_net']:
                issues.append(key + ':no_usable_net')
            if slot == 'market' and 'flow_source' not in summary and meta['flow_source'] == '新浪':
                issues.append(key + ':summary_source')
                return None
        return frame, original
    except (ValueError, TypeError, OverflowError) as exc:
        issues.append(key + ':invalid_snapshot')
        info['reason'] = str(exc) if str(exc) in {
            '午间日期或摘要不符', '快照交易日不符', '主板代码无效或重复', '快照为空或列不符',
            '收盘资金来源与摘要冲突', '收盘覆盖与摘要不符', '纯行情标签与资金列冲突',
        } else '格式或数值无效'
        return None


def _continuity(prior, auction, result):
    previous = finance_auction._previous(prior[0])
    frame, raw = auction
    rows = frame.loc[frame.code.isin(previous) & frame.name.fillna('').map(board.tradable_name)].set_index('code')
    values = rows[['amount', 'close', 'pct']].apply(pd.to_numeric, errors='coerce').replace(
        [float('inf'), -float('inf')], float('nan'))
    paired = values.loc[values.amount.gt(0) & values.close.gt(0) & values.pct.notna()]
    gap = ((paired.close / paired.index.map(previous) - 1) * 100 - paired.pct).abs()
    # 竞价档无昨收：除权等可能性没有当时凭据，不能用当天收盘档来消除差异。
    unexplained = sorted(gap.index[gap.gt(.011)])
    new = paired.loc[gap.le(.011), 'pct'].to_dict()
    # 与 brief._auction 的逐行口径对照；该函数绑定生产目录，不能直接切换它的全局路径。
    old_previous = finance_auction._previous(prior[1])
    number = finance_auction.brief._number
    old = {r.code: r.pct for r in raw.itertuples() if r.code in old_previous
           and isinstance(r.name, str) and board.tradable_name(r.name)
           and number(r.amount) and r.amount > 0 and number(r.close) and r.close > 0 and number(r.pct)
           and abs((r.close / old_previous[r.code] - 1) * 100 - r.pct) <= .011}
    result['continuity'] = dict(eligible=len(previous), comparable=len(paired),
                                missing_codes=len(previous.keys() - set(frame.code)),
                                unexplained=len(unexplained), unexplained_codes=unexplained,
                                old_valid=len(old), new_valid=len(new), code_diff=len(old.keys() ^ new.keys()),
                                pct_diff=sum(old[c] != new[c] for c in old.keys() & new.keys()))
    if new != old:
        result['issues'].append('continuity:old_new_diff')
    if not len(paired):
        result['issues'].append('continuity:no_comparable')
    elif not new or (len(unexplained) > 1 and len(new) < .95 * len(paired)):
        result['issues'].append('continuity:price_mismatch')


def _splits(day, market, midday, result):
    splits = sessions._splits(market, midday)
    folder = sessions._DAILY / day
    noon = flow_audit.batch(folder, True, 0)
    close = flow_audit.batch(folder, False, 0)
    same = close.source == noon.source and close.source in sources.FLOW_NAMES.values()
    bad = sources.invalid_amounts(close.rows, noon.rows)
    paired = close.rows.net_main.dropna().index.intersection(noon.rows.net_main.dropna().index)
    if same:
        bad.update(sources.invalid_splits(close.rows.loc[paired], noon.rows.loc[paired]))
    valid = paired.difference(list(bad)) if same else paired[:0]
    old_am = noon.rows.loc[valid, 'net_main']
    old_pm = close.rows.loc[valid, 'net_main'] - old_am
    new = splits.loc[splits.status.eq('ok')]
    common = valid.intersection(new.index)
    stats = result['splits'] = dict(same_source=same, status=splits.status.value_counts().to_dict(),
                                   amount_issues=dict(Counter(bad.values())), old_valid=len(valid), new_valid=len(new),
                                   code_diff=len(valid.symmetric_difference(new.index)),
                                   am_diff=int(old_am.loc[common].ne(new.net_am.loc[common]).sum()),
                                   pm_diff=int(old_pm.loc[common].ne(new.net_pm.loc[common]).sum()))
    if any(stats[k] for k in ('code_diff', 'am_diff', 'pm_diff')):
        result['issues'].append('splits:old_new_diff')
    if bad or 'invalid_amount' in stats['status'] or result['market']['exceeds_amount'] or result['midday']['exceeds_amount']:
        result['issues'].append('splits:invalid_amount')
    if 'source_conflict' in stats['status']:
        result['issues'].append('splits:source_conflict')
    elif new.empty:
        result['issues'].append('splits:no_usable_net')


def inspect_daily(day: str, stage: str, previous: str) -> dict:
    """按 am/noon/close 累积核对；缺档时保留已读文件指纹，不将不可核数量记作零。"""
    if stage not in ('am', 'noon', 'close'):
        raise ValueError('未知时段')
    result = dict(day=day, stage=stage, previous=previous, issues=[], files={})
    try:
        adjacent = finance_auction._following(previous) == day
    except ValueError:
        adjacent = False
    if not adjacent:
        result['issues'].append('continuity:non_adjacent')
        return result
    prior = _snapshot(previous, 'market', 'previous_market', result)
    auction = _snapshot(day, 'auction', 'auction', result)
    if prior and auction and result['auction']['marker']:
        _continuity(prior, auction, result)
    if stage != 'am':
        midday = _snapshot(day, 'midday', 'midday', result)
    if stage == 'close':
        market = _snapshot(day, 'market', 'market', result)
        if market and midday:
            _splits(day, market[0], midday[0], result)
    if prior:
        for key in ('auction', 'midday', 'market'):
            count = result.get(key, {}).get('rows')
            if count is not None and count < .95 * len(prior[0]):
                result['issues'].append(key + ':low_coverage')
    return result
