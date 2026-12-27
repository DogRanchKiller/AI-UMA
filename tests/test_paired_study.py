from ashare import scorecard_pairs, scorecard


def test_reversal_and_overlap_disclosed():
    def pair(day, end, diff, missing=0):
        return dict(signal_day=day, target_day=day, end=end, complete=True, diff=diff,
                    left=dict(counts={'成交':1}), right=dict(counts={'缺数':missing, '成交':100}))
    rows = [pair('03','04',.8), pair('01','03',.03), pair('05','06',-.05,1)]
    result = scorecard_pairs.compare(rows, scorecard._verdict)
    assert result['strict']['mean'] == .03 and result['estimated']['n'] == 2
    assert result['gaps']['right_missing'] == 1 and result['skipped'] == {'strict':1,'estimated':1}
    assert result['reversal'] and '证据不足' in result['conclusion']
