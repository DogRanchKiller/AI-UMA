"""财富助手隔离演练。样例账、任务和研究依赖只恢复到新目录。"""
import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import tempfile

from ashare import wealth_book, wealth_tasks
from scripts import release


DAY = r'[0-9]{4}-[0-9]{2}-[0-9]{2}'
INPUT = re.compile(
    rf'daily/{DAY}/(?:auction\.csv|market\.csv|midday\.csv|midday\.sha256|midday_source\.txt|source\.txt|summary\.json)'
    rf'|decision/D1/plans/{DAY}\.json'
    rf'|minute/{DAY}/(?:plan|radar-base|radar-noon|(?:slots|radar)/[0-9]{{4}}|clocks/(?:slots|radar)/[0-9]{{4}}-[a-f0-9]{{64}})\.json')


def freeze(archives, target):
    """将服务实际使用的公开档案按原相对布局封存到独立的新目录。"""
    root = archives.parents[3]
    if (archives.relative_to(root).parts[:3] != ('acceptance','wealth','W02')
            or archives.resolve()!=archives or target.resolve()!=target or target.exists()):
        raise ValueError('需要 W02 版本目录和新的独立封存目录')
    files = {}

    def include(path, expected=None):
        if path.resolve()!=path or not path.is_file():
            raise ValueError(f'原档缺失或链接：{path.name}')
        name = path.relative_to(root.parent).as_posix()
        if name not in files:
            files[name] = release.digest(path)
        if expected is not None and files[name]!=expected:
            raise ValueError(f'原档摘要不符：{name}')

    seen = set()
    for seal in archives.glob('????-??-??/*.json.gz'):
        include(seal)
        raw = gzip.decompress(seal.read_bytes())
        report = json.loads(raw)
        day, stage = report['day'], report['stage']
        if (not re.fullmatch(DAY, day) or day!=seal.parent.name or stage not in ('am','noon','close','final')
                or seal.name!=f'{stage}-{sha256(raw).hexdigest()}.json.gz' or (day,stage) in seen
                or not report['receipt'] or report['mode'] not in ('live','replay')):
            raise ValueError('封存重复、回执缺失或摘要不符')
        seen.add((day,stage))
        for prefix, entries in (('',report['inputs']), (f'minute/{day}/',report['files'])):
            for name, digest in entries.items():
                if not INPUT.fullmatch(prefix+name) or not digest:
                    raise ValueError('封存输入超出范围或缺少摘要')
                include(root/(prefix+name), digest)
    if not seen:
        raise ValueError('无行情封存')
    for folder, pattern in ((archives.parents[1]/'R04','????-??-??/baskets.json'),
                            (archives.parents[1]/'W05'/archives.name,'????-??-??/exits.json'),
                            (root/'research/model-lab','latest.json')):
        latest = max(folder.glob(pattern), default=None)
        if latest:
            include(latest)
    brief = max((root/'brief').glob('????-??-??.json'), default=None)
    if brief:
        include(brief)
        day = brief.stem
        include(root/'daily'/day/'market.csv')
        page = root.parent/'复盘/个股分析.html'
        if page.is_file():
            include(page)
            if (day,'final') in seen:
                from ashare.brief import _stocks
                _, _, dates = _stocks(day, page.read_text('utf8'))
                include(root/'daily'/day/'picks.csv')
                for stamp in dates[-5:]:
                    if not re.fullmatch(DAY, stamp):
                        raise ValueError('个股页日期无效')
                    include(root/'daily'/stamp/'source.txt')
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp)/'snapshot'
        for name in files:
            dest = stage/name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(root.parent/name, dest)
        if release.files(stage)!=files:
            raise ValueError('复制期间原档发生变化')
        stage.rename(target)
    return target/archives.relative_to(root.parent)


def step(folder):
    """无需浏览器的单次任务入口。离线样例服务停止后使用。"""
    release.isolated(folder)
    with release.exclusive(folder):
        office = wealth_tasks.Office(folder/'trial-state.json', release.read(folder/'office.json'), history=True)
        return office.step()


def _portable_state(tasks):
    return json.dumps(dict(tasks, memories={}), sort_keys=True).encode()


def checkpoint(folder, account):
    release.isolated(folder)
    events, head = wealth_book.load(folder, account)
    state = wealth_book.replay(account, events)
    tasks = release.read(folder/'trial-state.json')
    if any(t['state']=='执行中' for t in tasks['tasks'].values()):
        raise ValueError('先完成在途任务或恢复断点')
    files = {}
    for path in folder.rglob('*'):
        if path.is_symlink() or path.is_junction():
            raise ValueError('样例归档不接受链接')
        if path.is_dir() or path==folder/'runtime.lock':
            continue
        name = path.relative_to(folder).as_posix()
        if name in ('trial-state.chat.json','sample-exceptions.db') or name.startswith('private-trial/'):
            continue
        if name=='trial-state.json' and tasks['memories']:
            # 本机的草稿、规则与偏好均不随可搬运样例恢复。
            files[name] = sha256(_portable_state(tasks)).hexdigest()
            continue
        if (name not in ('trial-state.json','office.json','quotes.js')
                and not re.fullmatch(rf'close-research/{DAY}\.json', name)
                and not name.startswith((account+'/', 'market/', 'receipts/', 'reports/', 'sealed/'))):
            raise ValueError('样例归档范围外的文件')
        files[name] = release.digest(path)
    for path in (folder/'reports/assets').glob('*.json'):
        report = release.read(path)
        if release.key(report)!=path.stem or not re.fullmatch('[a-f0-9]{64}', report.get('source','')):
            raise ValueError('多资产报告摘要或来源不符')
        source = 'sealed/assets/'+report['source']+'.json'
        if source not in files or release.key(release.read(folder/source))!=report['source']:
            raise ValueError('多资产复算资料缺失或摘要不符')
    return dict(account=account, head=head, version=len(events), cash=state['cash'],
                positions=state['positions'], sellable=state['sellable'], files=files)


def recover(base, source, target, account, common, final):
    """核对两端停写时分别留存的摘要，沿原账本重放增量。全程不启用写入和通知。"""
    if target.resolve()!=target or target.exists() or target.is_relative_to(base) or target.is_relative_to(source):
        raise ValueError('需要独立的新恢复目录')
    with release.exclusive(base), release.exclusive(source):
        before = checkpoint(base, account)
        after = checkpoint(source, account)
        if release.key(before)!=common or release.key(after)!=final:
            raise ValueError('停写后原件已变化')
        for name, digest in before['files'].items():
            if name not in ('trial-state.json','office.json') and after['files'].get(name)!=digest:
                raise ValueError('最后一致点之后原件缺失或改写')
        prior = release.read(base/'trial-state.json')
        history = prior['log']
        user_tasks = {key for key, task in prior['tasks'].items() if task['source']=='用户'}
        state = release.read(source/'trial-state.json')
        prefix = state['log'][:len(history)]
        if len(prefix)!=len(history):
            raise ValueError('任务日志分叉')
        for old, new in zip(history,prefix):
            if new==old:
                continue
            removed = dict(at=old['at'], key='任务中心', action='委托已删除', removed=release.key(old))
            if new!=removed or old['key'] not in user_tasks:
                raise ValueError('任务日志分叉')
        events, _ = wealth_book.load(source, account)
        with tempfile.TemporaryDirectory(dir=target.parent) as work:
            stage = Path(work)/'recovered'
            stage.mkdir()
            for name in before['files']:
                if name=='trial-state.json':
                    continue
                dest = stage/name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(base/name, dest)
            if state['memories']:
                (stage/'trial-state.json').write_bytes(_portable_state(state))
            else:
                shutil.copyfile(source/'trial-state.json', stage/'trial-state.json')
            for event in events[before['version']:]:
                wealth_book.confirm(stage, account, event)
            for name, digest in after['files'].items():
                if name=='trial-state.json' or name.startswith(account+'/') or before['files'].get(name)==digest:
                    continue
                dest = stage/name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source/name, dest)
            if checkpoint(stage, account)!=after or checkpoint(source, account)!=after:
                raise ValueError('恢复后内容或余额不符')
            stage.rename(target)
        return after


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path, help='独立样例目录，含 office.json')
    args = parser.parse_args()
    print('已执行一步' if step(args.folder.resolve()) else '暂无到期任务')
