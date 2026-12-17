"""在香港已初始化的目录上更新程序。运行数据、登录配置和定时任务由原目录管理。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def location(root, name):
    parts = Path(name).parts
    if not parts or '..' in parts or Path(name).is_absolute() or Path(name).as_posix()!=name:
        raise ValueError(name)
    if not (name.startswith(('app/', 'preopen/app/', 'state/data/wt/finance-1217/'))
            or name in ('preopen/hk_preopen.py', 'wechat/wechat_hk.py', 'reader/preopen.html', 'bin/git')
            or re.fullmatch(r'hk_[a-z_]+\.py',name)):
        raise ValueError(name)
    if name.startswith('state/data/wt/finance-1217/data/'):
        raise ValueError(name)
    if parts[0] == 'preopen':
        base, parts = root.parents[1]/'ashare-preopen', parts[1:]
    elif parts[0] == 'wechat':
        base, parts = root.parents[1]/'.ashare-wechat', parts[1:]
    else:
        base = root
    path = base.joinpath(*parts)
    if path.resolve() != path:
        raise ValueError(f'程序路径含链接：{name}')
    return path


def replace(src, dest, mode):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as folder:
        tmp = Path(folder)/'file'
        shutil.copyfile(src, tmp)
        tmp.chmod(mode)
        tmp.replace(dest)


def verify(root, manifest):
    for name, expected in manifest.items():
        path = location(root, name)
        if not path.is_file() or digest(path) != expected:
            raise ValueError(f'在用程序与交付清单不符：{name}')
    if not os.access(root/'bin/git', os.X_OK):
        raise ValueError('Git 入口不可执行')


def rollback(root, backup):
    previous = json.loads((backup/'previous.json').read_bytes())
    for name, old in previous.items():
        dst = location(root, name)
        if old is None:
            if dst.exists():
                saved = backup/'withdrawn'/name
                saved.parent.mkdir(parents=True, exist_ok=True)
                dst.replace(saved)
        else:
            src = backup/'files'/name
            if digest(src) != old:
                raise ValueError(f'旧版校验失败：{name}')
            replace(src, dst, src.stat().st_mode & 0o777)
    print('已回退', len(previous))


def install(root, source, backup, manifest):
    previous = {}
    backup.mkdir(parents=True, exist_ok=False)
    for name, expected in manifest.items():
        src = source/name
        dst = location(root, name)
        if src.resolve() != src or digest(src) != expected:
            raise ValueError(f'安装源校验失败：{name}')
        old = digest(dst) if dst.exists() else None
        if old == expected:
            continue
        previous[name] = old
        if old is not None:
            target = backup/'files'/name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dst, target)
    (backup/'previous.json').write_text(json.dumps(previous))
    # 首次升级从已安装的程序提取原有目标摘要，仅留在本人私有目录。
    wx = location(root, 'wechat/wechat_hk.py')
    pin = wx.with_name('target.sha256')
    if not pin.exists():
        match = re.search(rb"^TARGET = '([0-9a-f]{64})'$", wx.read_bytes(), re.M)
        if not match:
            raise ValueError('未配置微信接收目标摘要')
        with pin.open('xb') as f:
            f.write(match[1]+b'\n')
    if pin.is_symlink() or pin.stat().st_mode & 0o077 or not re.fullmatch(rb'[a-f0-9]{64}',pin.read_bytes().strip()):
        raise ValueError('请检查微信接收目标摘要和文件权限')
    try:
        for name in previous:
            replace(source/name, location(root,name), 0o700 if name=='bin/git' else 0o600)
        verify(root,manifest)
    except BaseException:
        rollback(root,backup)
        raise
    print('已更新',len(previous),'校验通过',len(manifest))


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('install','verify','rollback'))
    parser.add_argument('source', type=Path)
    parser.add_argument('root', type=Path)
    args = parser.parse_args()
    source, root = args.source.resolve(), args.root.resolve()
    if not (root/'state/data/wt/finance-1217').is_dir() or not (root/'hk_runtime.py').is_file():
        raise SystemExit('需要指定已初始化的香港运行目录')
    backup = source.parent/'before'
    manifest = json.loads((source/'program.json').read_bytes())
    if args.action == 'install':
        install(root,source,backup,manifest)
    elif args.action == 'rollback':
        verify(root,manifest)
        rollback(root,backup)
    else:
        verify(root,manifest)
        print('校验通过',len(manifest))
