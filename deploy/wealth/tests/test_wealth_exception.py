from concurrent.futures import ThreadPoolExecutor

import pytest

from ashare import wealth_exception as trial


def read(folder, scene='pause'):
    return trial.handle(folder, dict(action='read', scene=scene))


def decide(folder, view, action, **update):
    payload = dict(action=action, scene=view['scene'], ticket=view['ticket'], confirmed=True)
    return trial.handle(folder, payload | update)


def test_pause_application_approval_and_atomic_single_use(tmp_path):
    view = read(tmp_path)
    assert view['qty'] == 0 and view['drawdown'] == .07
    case = view['case']
    assert case['scope'] == {'pause': True} and case['qty'] == 100
    assert (case['net'], case['loss'], view['stress'], view['room']) == (100500, 6150, 30900, 60000)
    for action in ('approve', 'use'):
        with pytest.raises(ValueError):
            decide(tmp_path, view, action)
    pending = decide(tmp_path, view, 'request')
    assert pending['status'] == 'requested' and pending == read(tmp_path)
    for change in ({'confirmed':1}, {'confirmed':False}, {'net':1}, {'scene':'budget'}, {'ticket':view['ticket']}):
        with pytest.raises(ValueError):
            decide(tmp_path, pending, 'approve', **change)
    with pytest.raises(ValueError):
        decide(tmp_path, pending, 'use')
    approved = decide(tmp_path, pending, 'approve')
    assert approved['status'] == 'approved' and approved == read(tmp_path)
    with pytest.raises(ValueError):
        decide(tmp_path, approved, 'use', confirmed=False)

    def consume(_):
        try:
            return decide(tmp_path, approved, 'use')['status']
        except ValueError:
            return 'rejected'

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(consume, range(2))) == ['rejected', 'used']
    saved = trial.handle(tmp_path, {'action':'read'})
    assert saved['case'] == case and not saved['actions']
    assert saved['state']['paused'] and saved['state']['exposure_cap'] == 0
    assert [row['action'] for row in saved['history']] == ['request', 'approve', 'use']
    for action in ('request', 'approve', 'use', 'cancel'):
        with pytest.raises(ValueError):
            decide(tmp_path, saved, action)


def test_cancel_reapply_and_change_in_inputs(tmp_path, monkeypatch):
    first = decide(tmp_path, read(tmp_path), 'request')
    again = decide(tmp_path, decide(tmp_path, first, 'cancel'), 'request')
    with pytest.raises(ValueError):
        decide(tmp_path, first, 'approve')
    approved = decide(tmp_path, again, 'approve')
    monkeypatch.setattr(trial, '_AT', '2026-12-17T10:13:06')
    with pytest.raises(ValueError):
        decide(tmp_path, approved, 'use')
    changed = read(tmp_path)
    assert changed['stale'] and changed['actions'] == ['cancel']
    with pytest.raises(ValueError):
        decide(tmp_path, changed, 'use')
    assert decide(tmp_path, changed, 'cancel')['status'] == 'ready'


def test_budget_and_sector_stay_separate(tmp_path):
    first = read(tmp_path, 'budget')
    assert first['qty'] == 100 and first['case']['qty'] == 300
    assert first['case']['scope'] == {'first_loss':100}
    assert first['basis']['first_loss']['bp'] == 50
    other = tmp_path/'another'
    with pytest.raises(ValueError):
        decide(other, first, 'request')
    for action in ('request', 'approve', 'use'):
        first = decide(tmp_path, first, action)
    assert trial.handle(tmp_path, {'action':'read'}) == first
    assert first['qty'] == 100 and first['basis']['first_loss']['bp'] == 50
    sector = read(tmp_path, 'sector')
    assert sector['qty'] == 0 and sector['case']['qty'] == 100 and not sector['history']
    assert sector['case']['scope'] == {'sector':3500} and sector['basis']['sector']['bp'] == 2000
    assert sector['basis']['cumulative']['bp'] == 300 and first['basis']['cumulative']['bp'] == 150


@pytest.mark.parametrize('scene', ['limit', 'missing', 'unchecked', 'deposit'])
def test_blocked_samples(tmp_path, scene):
    view = read(tmp_path, scene)
    assert view['actions'] == [] and not view.get('case')
    if 'close' in view:
        assert view['close']['proposal'] is None
        assert view['close']['profit'] == (0 if scene == 'deposit' else 300000)
    for action in ('request', 'accept', 'first'):
        with pytest.raises(ValueError):
            decide(tmp_path, view, action)


def test_recovery_and_profit_decisions(tmp_path):
    paused = read(tmp_path, 'recovery')
    assert paused['state']['paused'] and paused['drawdown'] == 0
    with pytest.raises(ValueError):
        decide(tmp_path, paused, 'upgrade')
    first = decide(tmp_path, paused, 'first')
    assert first['state']['exposure_cap'] == 1500 and first == read(tmp_path, 'recovery')
    with pytest.raises(ValueError):
        decide(tmp_path, first, 'upgrade', confirmed=False)
    assert decide(tmp_path, first, 'upgrade')['state']['exposure_cap'] == 2500
    assert read(tmp_path)['state']['paused']
    gain = read(tmp_path, 'income')
    assert gain['close']['proposal']['extra_room'] == 23000
    assert gain['close']['proposal']['profit_at_floor'] == 47000
    accepted = decide(tmp_path, gain, 'accept')
    assert accepted['close']['active_drawdown_bp'] == 1000 and not accepted['actions']
    with pytest.raises(ValueError):
        decide(tmp_path, gain, 'accept')


@pytest.mark.parametrize('bad', [None, {}, {'action':'read','scene':[]}, {'action':'read','scene':'live'},
                                {'action':'read','account':'x'}, {'action':'order'}, {'action':'approve'}])
def test_reject_external_data(tmp_path, bad):
    with pytest.raises(ValueError):
        trial.handle(tmp_path, bad)
