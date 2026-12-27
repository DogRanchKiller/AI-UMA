from datetime import datetime
import json

import pytest

from ashare import bars, paper, paths, research_audit, study_models
from ashare.lab import blind, review, sample
from helpers import make_bars


DAY = '2026-12-16'


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    days = research_audit.sessions('2026-08-01', '2026-12-18')
    frame = make_bars('sh600001', [10.] * len(days), days=days)
    bars.save(frame, tmp_path/'bars.csv.gz')
    panel, _ = sample._panel(frame, days, frame.iloc[:0], tmp_path/'daily')
    stage = review.run(dict(day=DAY, panel=panel, results={'3': {'candidates': [
        dict(code='sh600001', strategy='测试', horizon=1)]}}))
    folder = tmp_path/'research/model-lab/blind'/DAY
    blind.publish(folder, stage, 'test', datetime.fromisoformat(DAY+'T16:00+08:00'))
    for name, role in review.ROLES.items():
        row = dict(stage['packets'][role]['answers'][0], reviewer=name, evidence='r1=0',
                   risk='反例'+name, invalidate='次日跌破均线', check=dict(field='gap_ma5', op='<', value=0),
                   p_net_positive={'Birch': .6, 'Cedar': .8, 'Maple': None}[name])
        target = folder/'answers'/f'{name}.json'
        paper._write(target, [row])
        digest = paper._digest(target)
        paper._write(folder/'receipts'/f'{name}.json', dict(at=DAY+('T21:20' if role=='challenge' else 'T21:10')+'+08:00',
                     seal=paper._digest(folder/'seal.json'), answer=digest))
        call = dict(attempt=1, started_at=DAY+('T21:18' if role=='challenge' else 'T21:08')+'+08:00', model='private-'+name, returned='private-'+name,
                    version='private-v1', actual_model='private-backend-'+name, ms=123,
                    response_id='private-id-'+name, context_id='private-session-'+name)
        paper._write(tmp_path/'ai-runs'/DAY/f'{name}.receipt.json', dict(
            call, trial=False, at=DAY+('T21:19' if role=='challenge' else 'T21:09')+'+08:00', input_sha256=paper._digest(folder/f'{role}.json'),
            output_sha256=digest, calls=[dict(call, cost_fen=2)], cost=2, other='private-field',
            reviewer=name, role=role, seal_sha256=paper._digest(folder/'seal.json'),
            quality=dict(accepted_rows=1, corrected=False, estimates=int(name!='Maple'))))
    return folder


def test_cutoff_and_scoring_from_sealed_answers(archive):
    assert not study_models.build('2026-12-15')['batches']
    today = study_models.build(DAY)
    assert today['independent'] and today['reviewed'] == 1
    assert today['coverage']['single'] == ['涨跌幅']
    assert today['coverage']['duplicates'] == 2
    assert today['coverage']['origins'] == 1
    assert any('单一来源主张为涨跌幅' in row['detail'] for row in today['rows'])
    assert today['batches'][0]['slots']['Birch']['ms'] == 123
    assert today['forward']['1']['n'] == 0
    assert today['cases'][0]['status'] == '待次日开盘'
    assert 'private-' not in json.dumps(today, allow_nan=False)
    later = study_models.build('2026-12-18')
    assert later['forward']['1'] == dict(n=1, brier=pytest.approx(.49), verdict='样本不足')
    assert later['reviewed'] == 0 and not later['independent']
    assert later['coverage'] is None and '证据覆盖未知' in later['summary']
    assert any('无可核题包' in gap for gap in later['gaps'])


@pytest.mark.parametrize('changes, issue', [
    ({'model': 'private-birch', 'returned': 'private-birch'}, '模型重复'),
    ({'actual_model': ' PRIVATE-backend-Birch '}, '实际模型重复'),
    ({'actual_model': ''}, '缺实际模型'),
    ({'reviewer': 'Birch'}, '回执与原卷不符'),
    ({'seal_sha256': 'wrong'}, '回执与原卷不符'),
    ({'response_id': 'private-id-Birch'}, '响应凭证重复'),
    ({'context_id': 'private-session-Birch'}, '上下文重复'),
    ({'output_sha256': 'wrong'}, '回执与原卷不符'),
    ({'trial': True}, '回执与原卷不符'),
    ({'timeout': True}, '超时'),
    ({'at': DAY+'T21:11+08:00'}, '回执与原卷不符'),
    ({'returned': ''}, '缺实际模型'),
])
def test_call_failures_cannot_be_promoted(archive, changes, issue):
    proof = paths.DATA/'ai-runs'/DAY/'Cedar.receipt.json'
    paper._write(proof, {**paper._read(proof), **changes})
    report = study_models.build(DAY)
    assert not report['independent'] and report['reviewed'] == 0
    assert '模型独立性待核' in report['summary']
    assert any(issue in gap for gap in report['gaps'])
    assert 'private-' not in json.dumps(report, allow_nan=False)


def test_missing_reviewer_and_tampered_answer_are_not_scored(archive):
    (archive/'answers/Maple.json').unlink()
    (archive/'receipts/Birch.json').unlink()
    target = archive/'answers/Cedar.json'
    target.write_bytes(target.read_bytes()+b' ')
    result = study_models.build('2026-12-18')
    assert result['batches'][0]['missing'] == 3
    assert result['forward']['1']['n'] == 0
    assert any('Maple 缺卷' in gap for gap in result['gaps'])


@pytest.fixture
def corrected(archive):
    folder = paths.DATA/'ai-runs'/DAY
    for name in review.ROLES:
        path = folder/f'{name}.receipt.json'
        proof = paper._read(path)
        last = {key:proof[key] for key in ('model','returned','actual_model','version','response_id','context_id')}
        last.update(attempt=2, started_at=proof['started_at'], ms=23, cost_fen=1)
        first = dict(last, attempt=1, started_at=DAY+('T21:17' if name=='Maple' else 'T21:07')+'+08:00', ms=100,
                     response_id='first-'+name, context_id='context-'+name)
        proof.update(attempt=2, started_at=last['started_at'], calls=[first, last],
                     quality=dict(accepted_rows=1, corrected=True, estimates=int(name!='Maple')))
        paper._write(path, proof)
    return folder


def test_challenge_first_attempt_must_follow_both_submissions(corrected):
    path = corrected/'Maple.receipt.json'
    proof = paper._read(path)
    proof['calls'][0]['started_at'] = DAY+'T21:09+08:00'
    paper._write(path,proof)
    report = study_models.build(DAY)
    assert not report['independent'] and not report['reviewed']
    assert any('未核齐独立答卷' in issue for issue in report['gaps'])


def test_first_calls_cannot_share_identity_before_distinct_corrections(corrected):
    assert study_models.build(DAY)['independent']
    for path in corrected.glob('*.receipt.json'):
        proof = paper._read(path)
        proof['calls'][0].update(actual_model='shared', response_id='shared-response', context_id='shared-context')
        paper._write(path, proof)
    report = study_models.build(DAY)
    assert not report['independent'] and report['reviewed'] == 0
    for issue in ('实际模型重复', '响应凭证重复', '上下文重复'):
        assert any(issue in gap for gap in report['gaps'])
    assert 'shared' not in json.dumps(report)


@pytest.mark.parametrize('change', ['first_missing', 'last_missing', 'last_differs', 'summary_missing',
                                    'order', 'truncated', 'missing', 'cost', 'quality', 'cross_attempt'])
def test_all_call_evidence_must_match_before_counting(corrected, change):
    path = corrected/'Cedar.receipt.json'
    proof = paper._read(path)
    first, last = proof['calls']
    if change == 'first_missing':
        first.pop('version')
    elif change == 'last_missing':
        last.pop('context_id')
    elif change == 'last_differs':
        last['actual_model'] = 'other'
    elif change == 'summary_missing':
        proof.pop('response_id')
    elif change == 'order':
        first['attempt'] = 2
    elif change == 'truncated':
        proof['calls'] = [last]
    elif change == 'missing':
        proof.pop('calls')
    elif change == 'cost':
        first['cost_fen'] = 99
    elif change == 'quality':
        proof['quality']['corrected'] = False
    else:
        first['response_id'] = 'private-id-Birch'
    paper._write(path, proof)
    report = study_models.build(DAY)
    assert not report['independent'] and report['reviewed'] == 0
    assert '当日收卷 3/3' in report['summary']
    assert report['batches'][0]['calls'] == (3 if change == 'cross_attempt' else 2)
    assert study_models.build('2026-12-18')['forward']['1']['brier'] == pytest.approx(.49)


@pytest.mark.parametrize('changes, issue', [
    ({'risk': '反例Birch'}, '答卷内容重复'),
    ({'evidence': 'r1=8'}, '引用错误'),
    ({'p_net_positive': None}, '弃评'),
    ({'p_net_positive': .2}, '方向分歧'),
])
def test_content_review_is_separate_from_receipt_checks(archive, changes, issue):
    target = archive/'answers/Cedar.json'
    paper._write(target, [{**paper._read(target)[0], **changes}])
    receipt = archive/'receipts/Cedar.json'
    proof = paths.DATA/'ai-runs'/DAY/'Cedar.receipt.json'
    paper._write(receipt, dict(paper._read(receipt), answer=paper._digest(target)))
    record = paper._read(proof)
    record['quality']['estimates'] = int(paper._read(target)[0]['p_net_positive'] is not None)
    paper._write(proof, dict(record, output_sha256=paper._digest(target)))
    report = study_models.build(DAY)
    assert report['batches'][0]['calls'] == 3
    assert report['reviewed'] == 0
    assert any(issue in r for r in report['cases'][0]['reasons'])


def _documents(folder, docs, citations, evidence='合同签署'):
    seal = paper._read(folder/'seal.json')
    key, = seal['cases']
    for role in seal['packets']:
        path = folder/f'{role}.json'
        paper._write(path, dict(paper._read(path), sources={key: docs}))
        seal['packets'][role] = paper._digest(path)
    paper._write(folder/'seal.json', seal)
    for name, role in review.ROLES.items():
        path = folder/'answers'/f'{name}.json'
        row, = paper._read(path)
        row.update(evidence=evidence, citations=citations[name])
        paper._write(path, [row])
        receipt = folder/'receipts'/f'{name}.json'
        paper._write(receipt, dict(paper._read(receipt), seal=paper._digest(folder/'seal.json'),
                                   answer=paper._digest(path)))
        proof = paths.DATA/'ai-runs'/DAY/f'{name}.receipt.json'
        paper._write(proof, dict(paper._read(proof), input_sha256=seal['packets'][role], seal_sha256=paper._digest(folder/'seal.json'),
                                 output_sha256=paper._digest(path)))


def test_reprints_and_counterevidence_change_only_affected_claim(archive):
    docs = {
        'original': dict(at=DAY+'T12:00+08:00', origin='original', text='private-合同签署，明年交货',
                         claims={'签署': dict(quote='合同签署', stance='support'),
                                 '交货': dict(quote='明年交货', stance='support')}),
        'copy': dict(at=DAY+'T13:00+08:00', origin='original'),
        'mirror': dict(at=DAY+'T14:00+08:00', origin='copy'),
    }
    citations = {name: [dict(source=source, claim='签署')] for name, source in zip(review.ROLES, docs)}
    citations['Birch'].append(dict(source='original', claim='交货'))
    _documents(archive, docs, citations)
    first = study_models.build(DAY)
    cov = first['coverage']
    assert first['independent'] and cov['origins'] == 1
    assert cov['traced'] == 4 and cov['duplicates'] == 2 and cov['unique'] == 2
    assert len(cov['single']) == 2 and not cov['confirmed']
    assert any('缺少独立佐证' in gap for gap in first['gaps'])
    docs['customer'] = dict(at=DAY+'T15:00+08:00', origin='customer', text='private-合同未签署',
                            claims={'签署': dict(quote='合同未签署', stance='counter')})
    citations['Maple'].append(dict(source='customer', claim='签署', stance='support'))
    _documents(archive, docs, citations)
    after = study_models.build(DAY)
    assert after['independent'] and after['reviewed'] == 0
    assert after['coverage']['origins'] == 2 and len(after['coverage']['challenged']) == 1
    assert after['coverage']['challenged'] == ['合同签署']
    assert after['coverage']['single'] == ['交货安排']
    assert len(after['coverage']['single']) == 1 and not after['coverage']['confirmed']
    assert any('出现反证' in row['detail'] and '重评' in row['detail'] for row in after['rows'])
    assert 'private-' not in json.dumps(after, ensure_ascii=False, allow_nan=False)


def test_repeated_citations_do_not_cover_an_unrelated_claim(archive):
    docs = {'root': dict(at=DAY+'T12:00+08:00', origin='root', text='公司已签订合同',
                         claims={'签署': dict(quote='公司已签订合同', stance='support')})}
    citations = {name: [dict(source='root', claim='签署')]*2 for name in review.ROLES}
    _documents(archive, docs, citations, '公司已签订合同。private-已收到全款')
    result = study_models.build(DAY)
    assert result['coverage']['unique'] == 1 and result['coverage']['duplicates'] == 5
    assert result['coverage']['unknown'] == 3 and result['reviewed'] == 0
    assert 'private-' not in json.dumps(result, ensure_ascii=False, allow_nan=False)


@pytest.mark.parametrize('origin, at, quote', [
    ('missing', '13:00', '原文'), ('copy', '13:00', '原文'),
    ('root', '16:01', '原文'), ('root', '13:00', '虚构摘录'),
])
def test_untraceable_references_never_become_independent(archive, origin, at, quote):
    docs = {'copy': dict(at=DAY+f'T{at}+08:00', origin=origin),
            'root': dict(at=DAY+'T12:00+08:00', origin='root', text='private-原文',
                         claims={'private-claim': dict(quote=quote, stance='support')})}
    citations = {name: [dict(source='copy', claim='private-claim', origin='fake')] for name in review.ROLES}
    _documents(archive, docs, citations)
    report = study_models.build(DAY)
    assert report['coverage']['origins'] == report['coverage']['unique'] == 0
    assert report['coverage']['unknown'] >= 3 and report['reviewed'] == 0
    assert any('原文未核' in row['detail'] for row in report['rows'])
    assert 'private-' not in json.dumps(report, ensure_ascii=False, allow_nan=False)


def test_missing_bars_cannot_prove_sealed_claims(archive):
    (paths.DATA/'bars.csv.gz').unlink()
    result = study_models.build(DAY)
    assert result['coverage']['traced'] == 0 and result['coverage']['unknown'] == 3
    assert result['reviewed'] == 0 and result['independent']
