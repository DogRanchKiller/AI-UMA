import pytest

from scripts import release


@pytest.fixture
def library(tmp_path):
    state = tmp_path/'state'
    state.mkdir()
    (state/'ledger').write_bytes(b'new entry')
    versions = []
    for data in ('first', 'second'):
        app = tmp_path/data
        app.mkdir()
        (app/'sample').write_text(data)
        v = release.version(app)
        versions.append(v)
        folder = tmp_path/'versions'/v
        folder.mkdir(parents=True)
        app.rename(folder/'app')
        release.write(folder/'receipt.json', dict(version=v, base=versions[0], seed='fixed', checks={}))
    release.write(tmp_path/'channel.json', dict(base=versions[0], current=versions[0], previous=None,
                                              digest='fixed', history=[]))
    return tmp_path, versions[1]


def test_unapproved_and_changed_candidate_keep_current(library):
    store, v = library
    before = (store/'channel.json').read_bytes()
    with pytest.raises(ValueError, match='没有该版本'):
        release.change(store, '0'*64)
    (store/'versions'/v/'app/sample').write_bytes(b'changed after test')
    with pytest.raises(ValueError, match='版本校验失败'):
        release.change(store, v)
    assert (store/'channel.json').read_bytes() == before


def test_busy_and_publish_enabled_do_not_launch_or_switch(library):
    store, v = library
    before = (store/'channel.json').read_bytes()
    with release.exclusive(store):
        with pytest.raises(ValueError, match='任务在运行'):
            release.change(store, v)
    (store/'state/publish_enabled').touch()
    with pytest.raises(ValueError, match='隔离副本'):
        release.change(store, v)
    with pytest.raises(ValueError, match='隔离副本'):
        release.run(store, 'ashare.cloud', ['verify'])
    assert (store/'channel.json').read_bytes() == before


def test_failed_preflight_never_changes_channel_or_state(library, monkeypatch):
    store, v = library
    before = (store/'channel.json').read_bytes()

    def failed(app, home, program, log):
        assert home != store/'state'
        (home/'ledger').write_bytes(b'temporary')
        raise ValueError('incompatible')

    monkeypatch.setattr(release,'child',failed)
    with pytest.raises(ValueError, match='incompatible'):
        release.change(store, v)
    assert (store/'channel.json').read_bytes() == before
    assert (store/'state/ledger').read_bytes() == b'new entry'


def test_replay_rejects_new_failure_missing_check_or_changed_minutes():
    original = {'分钟采样与核对':dict(ok=False, detail='2/3'), '四榜':dict(ok=True)}
    changed = {'分钟采样与核对':dict(ok=False, detail='1/3'), '四榜':dict(ok=False)}
    assert set(release.compare(original,changed)) == {'四榜','分钟采样与核对'}
    assert release.compare(original,{'分钟采样与核对':original['分钟采样与核对']}) == ['四榜']


def test_new_worktree_rejects_escape_and_occupied_directory(tmp_path):
    (tmp_path/'data/wt/feature').mkdir(parents=True)
    for name in ('../outside','feature','C:/elsewhere'):
        with pytest.raises(ValueError):
            release.new_tree(tmp_path,name)


def test_child_env_clears_formal_home_and_disallows_active_jobs(monkeypatch, tmp_path):
    monkeypatch.setenv('ASHARE_HOME','original')
    monkeypatch.setenv('ASHARE_REPORT_COPY_DIR','other')
    assert not any(k.startswith('ASHARE_') for k in release.child_env(None))
    assert release.child_env(tmp_path)['ASHARE_HOME'] == str(tmp_path)
    with pytest.raises(ValueError, match='离线命令'):
        release.run(tmp_path, 'ashare', ['auction'])
