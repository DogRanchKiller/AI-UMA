import json
import os

import pytest

from ashare import backup_store as store


def night(folder, files, name):
    rows = {}
    for rel, src in files.items():
        key = store.digest(src)
        store.put(folder, src, key)
        st = src.stat()
        rows[rel] = [key, st.st_size, st.st_mode & 0o777, st.st_mtime_ns]
    path = folder/name
    path.write_text(json.dumps(dict(format=store.FORMAT, day='2026-12-24', version='v', files=rows)), encoding='utf8')
    return path


@pytest.fixture
def box(tmp_path):
    src, folder = tmp_path/'src', tmp_path/'backup'
    src.mkdir()
    folder.mkdir()
    (src/'text').write_bytes(b'abc'*5000)
    (src/'same').write_bytes(b'abc'*5000)
    (src/'noise').write_bytes(os.urandom(5000))
    (src/'empty').write_bytes(b'')
    return src, folder


def objects(folder):
    return sorted(p for p in (folder/'objects').rglob('*') if p.is_file())


def test_same_content_kept_once_and_restored(box, tmp_path):
    src, folder = box
    files = {f'state/{p.name}': p for p in src.iterdir()}
    path = night(folder, files, 'hongkong-0.json')
    assert len(objects(folder)) == 3
    assert store.find(folder, store.digest(src/'text')).suffix == '.gz'
    assert store.find(folder, store.digest(src/'noise')).suffix == ''
    target = tmp_path/'out'
    store.restore(path, target, store.digest(path))
    for rel, p in files.items():
        assert (target/rel).read_bytes() == p.read_bytes()
        assert (target/rel).stat().st_mtime_ns//1000 == p.stat().st_mtime_ns//1000
    doc = json.loads((target/'manifest.json').read_bytes())
    assert doc['files']['state/text'] == store.digest(src/'text') and 'format' not in doc


def test_prune_keeps_every_referenced_night(box, tmp_path):
    src, folder = box
    first = night(folder, {'a': src/'text'}, 'hongkong-0.json')
    second = night(folder, {'a': src/'noise'}, 'hongkong-1.json')
    assert store.prune(folder) == 0
    for i, path in enumerate((first, second)):
        store.restore(path, tmp_path/str(i), store.digest(path))
    first.unlink()
    assert store.prune(folder) > 0
    assert objects(folder) == [store.find(folder, store.digest(src/'noise'))]
    second.write_text('{}')
    with pytest.raises(ValueError):
        store.prune(folder)
    assert len(objects(folder)) == 1


@pytest.mark.parametrize('name', ['text', 'noise'])
@pytest.mark.parametrize('damage', ['cut', 'flip', 'gone'])
def test_damaged_content_is_named_and_replaceable(box, tmp_path, name, damage):
    src, folder = box
    path, key = night(folder, {'a': src/name}, 'hongkong-0.json'), store.digest(src/name)
    item = store.find(folder, key)
    raw = item.read_bytes()
    if damage == 'gone':
        item.unlink()
    else:
        item.write_bytes(raw[:-9] if damage == 'cut' else raw[:20]+bytes([raw[20] ^ 255])+raw[21:])
    with pytest.raises(store.Damaged) as exc:
        store.restore(path, tmp_path/'out', store.digest(path))
    assert exc.value.digest == key and not (tmp_path/'out').exists()
    store.drop(folder, key)
    store.put(folder, src/name, key)
    store.restore(path, tmp_path/'out', store.digest(path))


def test_rejects_changed_source_manifest_and_unsafe_path(box, tmp_path):
    src, folder = box
    with pytest.raises(ValueError, match='发生变化'):
        store.put(folder, src/'text', 'a'*64)
    assert not objects(folder)
    path = night(folder, {'../x': src/'text'}, 'hongkong-0.json')
    with pytest.raises(ValueError, match='SHA256'):
        store.restore(path, tmp_path/'out', '0'*64)
    with pytest.raises(ValueError, match='不安全'):
        store.restore(path, tmp_path/'out', store.digest(path))
    assert not (tmp_path/'x').exists()
