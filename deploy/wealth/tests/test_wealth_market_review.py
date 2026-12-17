import gzip
from hashlib import sha256
import json

import pytest

from ashare.wealth_market_review import review


def test_review_links_blocked_split_and_stale_point_to_sealed_inputs(tmp_path):
    day, code = '2026-12-17', 'sz000586'
    reason = '累计净额绝对值超过成交额'
    folder = tmp_path / 'daily' / day
    folder.mkdir(parents=True)
    inputs = {}
    for slot, amount, net in [('midday', 100, -110), ('market', 200, -80)]:
        path = folder / (slot + '.csv')
        raw = f'code,name,amount,net_main\n{code},甲,{amount},{net}\n'.encode()
        path.write_bytes(raw)
        inputs[path.relative_to(tmp_path).as_posix()] = sha256(raw).hexdigest()
    gap = dict(channel='slots', minute='13:43', code=code, issues=['过期报价'], trigger=False, price=None)
    source = dict(source_label='腾讯行情 + 新浪资金（口径和东财不同）')
    issues = ['DAILY_SPLITS_INVALID_AMOUNT', f'PRIOR_ALERT:{day}:close']
    record = dict(day=day, stage='final', until='1500', receipt='example', mode='live', checked_at=day+'T19:36:00+08:00',
                  inputs=inputs, daily=dict(market=source, midday=source, splits=dict(status={reason: 1})),
                  gaps=[gap], blocked_flows={code: reason}, issues=issues, revisions={}, source='腾讯',
                  summary={'slots': dict(symbols={code: [2, 1, 1, 2]}, expected=2, valid=1)},
                  groups={'D1持仓': {}}, files={'slots/1343.json': 'a'*64})
    raw = json.dumps(record).encode()
    archive = tmp_path / day / f'final-{sha256(raw).hexdigest()}.json.gz'
    archive.parent.mkdir()
    archive.write_bytes(gzip.compress(raw))
    result = review(archive, tmp_path)
    assert result['issues'] == issues
    assert result['blocked_by_reason'][reason] == [dict(code=code, groups=[], focus=True,
        midday=dict(name='甲', amount='100', net_main='-110'), market=dict(name='甲', amount='200', net_main='-80'))]
    assert result['focus_gaps'] == [dict(**gap, path=f'minute/{day}/slots/1343.json',
                                         sha256='a'*64, blocked_flow_reason=reason)]
    (folder / 'midday.csv').write_bytes(b'changed')
    with pytest.raises(ValueError, match='midday.csv'):
        review(archive, tmp_path)
