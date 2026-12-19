from datetime import datetime
import hashlib
import json
import os

import pytest

from ashare import paths, study_customer


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    return tmp_path


def _save(path, text, at='2026-12-17T15:00:00+08:00'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())
    stamp = datetime.fromisoformat(at).timestamp()
    os.utime(path, (stamp, stamp))


def test_clipping_and_duplicate_notices(archive):
    row = dict(day='2026-12-17', title='关于签订供货合同的公告',
               url='https://static.cninfo.com.cn/finalpage/2026-12-17/12345.PDF')
    feed = dict(day=row['day'], start='2026-12-11', updated='2026-12-17T20:46:00+08:00',
                news={'sh600031': dict(source='巨潮', rows=[row])})
    for folder in ('decision', 'dialogue/events'):
        _save(archive / folder / '2026-12-17.json', json.dumps(feed))
    _save(archive / 'preview/co-1213/12345.txt', '后到文本', '2026-12-17T16:01:00Z')
    result = study_customer.build('2026-12-17')
    facts = [r for r in result['rows'] if 'code' in r]
    assert len(facts) == 1 and '未匹配巨潮 12345' in facts[0]['detail']
    assert '具名销售客户待核' in result['summary']
    later = study_customer.build('2026-12-18')
    assert '缺当日可见公告档' in later['summary']
    assert not any('code' in r for r in later['rows'])


def test_named_buyer_same_transaction_and_late_archive(archive):
    pages = [''] * 94
    pages[0] = '贵州茅台酒股份有限公司 2026 年半年度报告'
    pages[4] = '营业收入 90,703,260,964.48'
    pages[16] = ('贵州茅台集团营销有限公司 母公司的全资子公司 销售商品 销售商品 '
                 '销售价格与公司其他非关联经销商的购货价格相同 2,524,158,546.84')
    pages[93] = '贵州茅台集团营销有限公司 销售商品 2,524,158,546.84 3,590,930,495.58'
    file = archive / 'preview/co-1213/1225475868.txt'
    _save(file, '\f'.join(pages), '2026-12-18T00:00:00+08:00')
    assert '具名销售客户待核' in study_customer.build('2026-12-17')['summary']
    result = study_customer.build('2026-12-18')
    facts = [r for r in result['rows'] if r.get('code') == 'sh600519']
    assert len(facts) == 1 and '2.78%' in facts[0]['detail'] and '计一次' in facts[0]['detail']
    assert '1 家具名销售客户' in result['summary']
    pages[93] = pages[93].replace('销售商品', '采购商品')
    _save(file, '\f'.join(pages))
    assert '具名销售客户待核' in study_customer.build('2026-12-18')['summary']


def test_original_requires_correct_issuer_hash_and_observation(archive):
    root = archive / 'acceptance/wealth/R04/2026-12-17'
    pdf = root / 'public/1225642559.pdf'
    _save(pdf, 'fixture')
    _save(pdf.with_suffix('.txt'), '格尔软件股份有限公司 2026 年第三季度报告\f\f'
          '部分客户信息化投入节奏有所调整，项目验收与收入确认节奏相应放缓')
    record = dict(code='sh603232', observed='2026-12-17T16:10:00Z',
                  url='https://static.cninfo.com.cn/finalpage/2026-10-30/1225642559.PDF',
                  sha256=hashlib.sha256(b'fixture').hexdigest())
    _save(root / 'originals.json', json.dumps([record, record, dict(record, code='sh600031',
          observed='2026-12-17T10:00:00Z')]))
    assert not any('code' in r for r in study_customer.build('2026-12-17')['rows'])
    later = study_customer.build('2026-12-18')
    facts = [r for r in later['rows'] if 'code' in r]
    assert len(facts) == 1 and '收入占比待核' in facts[0]['detail']
    assert '不能据此认定订单取消' in facts[0]['detail']
    _save(pdf, 'changed')
    assert not any('code' in r for r in study_customer.build('2026-12-18')['rows'])


def test_stress_independent_of_revenue_and_no_real_codes(archive):
    result = study_customer.build('2026-12-18')
    assert result['sources'] == []
    assert all(r['title'].startswith('【虚拟情景】') and 'code' not in r for r in result['rows'])
    assumptions, delay, cancel = [r['detail'] for r in result['rows']]
    assert '30%、15%、未知' in assumptions and '预算均与 X 无关' in assumptions
    assert '600～900 元' in delay and '1.50%～2.25%' in delay
    assert '戊替丙（跌 3%）损失 800 元' in delay and '丁替丙（跌 1%）损失 600 元' in delay
    assert '1,800～2,300 元' in cancel and '4.50%～5.75%' in cancel
    assert '戊替丙（跌 7%）损失 2,100 元' in cancel and '丁替丙（跌 2%）损失 1,600 元' in cancel
