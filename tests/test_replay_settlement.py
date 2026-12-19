import pandas as pd
import pytest

from ashare import decision_sim
from deploy import replay_settlement as replay


def test_replay_refuses_existing_home(tmp_path, monkeypatch):
    home = tmp_path / 'hk1219' / 'settlement' / 'run-existing'
    home.mkdir(parents=True)
    marker = home / 'keep'
    marker.write_text('existing')
    monkeypatch.setenv('ASHARE_HOME', str(home))
    monkeypatch.setattr(replay.paths, 'HOME', home)
    with pytest.raises(FileExistsError):
        replay.prepare(tmp_path / 'source')
    assert marker.read_text() == 'existing'


def test_replay_refuses_general_home(tmp_path, monkeypatch):
    home = tmp_path / 'live'
    monkeypatch.setenv('ASHARE_HOME', str(home))
    monkeypatch.setattr(replay.paths, 'HOME', home)
    with pytest.raises(ValueError, match='hk1219/settlement'):
        replay.prepare(tmp_path / 'source')
    assert not home.exists()


def test_prior_mark_requires_both_days():
    for prev, today in (({}, {'s': 5}), ({'s': 5}, {'s': 4.99}), ({'s': 4.99}, {'s': 5})):
        with pytest.raises(ValueError, match='昨收'):
            replay.check_marks({'s': 5}, prev, today)


def test_d1_reuses_market_price_rules():
    frame = pd.DataFrame([dict(code='sh600000', name='浦发银行', preclose=10, open=10.1,
                               high=10.5, low=10, close=10.3, volume=125),
                          dict(code='sh600001', name='ST示例', preclose=10, open=10.1,
                               high=10.5, low=10, close=10.3, volume=125)])
    assert decision_sim._market_bars(frame) == {
        'sh600000': dict(prev=1000, op=1010, close=1030, down=900, up=1100)}
