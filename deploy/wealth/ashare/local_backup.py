"""本机业务存档。按内容保存副本，按日期清单恢复到全新目录。"""
import argparse
import json
import re
import shutil
import tempfile
from datetime import date
from pathlib import Path

from . import backup, brief, paper, paths


INCOME = ('research/factor-study/income/returns.csv', 'research/factor-study/income/rolling.csv')
# 研究附件只在指定来源目录内取原件。策略和复盘含个人判断，跨机时仅随个人包迁移。
RESEARCH = (
    'research/million-exits/????-??-??.json',
    *(f'selection-study/????-??-??/{group}/{name}.json'
      for group in ('rule','ai','joint') for name in ('packet','receipt')),
    'scout/????-??-??/*/scan.json', 'scout/????-??-??/*/event-*.json',
    'scout-reviews/????-??-??/s[hz]??????-????????-??????-??????.json',
    'scout-eligibility/strategies/*/*.json', 'scout-eligibility/plans/????-??-??/*/*.json',
    'scout-execution/confirmed.json', 'supplement-close/????-??-??.json',
    'supplement-close/????-??-??-sources/*.json', 'supplement-close/????-??-??-sources/*.json.gz',
    'supplement-close/????-??-??-sources/market.candidate.csv', 'supplement-close/????-??-??-sources/flow/*.csv',
    'supplement-close/????-??-??-sources/flow/来源说明.md', 'supplement-close/????-??-??-sources/flow/raw/*.json',
    *(f'research-evidence/????-??-??/{folder}/*.{ext}' for folder, extensions in (
        ('context', ('csv', 'json', 'html')), ('exchange', ('json', 'meta', 'empty', 'xlsx')),
        ('flow-check', ('json', 'json.gz', 'jsonl')), ('market', ('json', 'jsonl')),
        ('minute', ('json', 'jsonl')), ('notice', ('json', 'sha256')),
        ('notice/raw', ('json', 'jsonl', 'PDF', 'jpg'))) for ext in extensions),
)
RESEARCH_ROOTS = tuple({pattern.partition('/')[0] + '/' for pattern in RESEARCH})
PATTERNS = (
    *RESEARCH, 'backup-receipts/????-??-??.json',
    *backup.FILES, 'themes/????-??-??.csv', 'themes/????-??-??_blocks.csv', 'recs/????-??-??.json',
    'automation/????-??-??-noon.txt', 'automation/????-??-??-close.txt',
    'decision/????-??-??.json', 'decision/D1/plans/????-??-??.json', 'decision/D1/book/????-??-??.json',
    'ai_million/opened.json', 'ai_million/account.json',
    *(f'ai_million/{folder}/*.json' for folder in ('plans', 'delivery', 'receipts', 'settlement', 'research', 'monitor')),
    'decision/research/????-??-??.json', 'decision/trials/????-??-??.json',
    'decision/supplements/????-??-??/*.json',
    'position_study/registration.json', 'position_study/registration-*.json', 'research/method-study.json',
    *INCOME, 'factors/*/registration.json', 'factors/*/history.json', 'factors/*/????-??-??.json',
    'income-forward/registration.json', 'income-forward/funds/????-??-??.json',
    'income-forward/months/????-??-??.json', 'income-forward/results/????-??-??.json',
    'focus-forward/????-??-??.json', 'focus-forward/paired.json',
    'p0-forward/registration.json', 'p0-forward/????-??-??.json', 'p0-forward/results/????-??-??.json',
    'research/factor-study/p0/inputs-v2/signals.parquet', 'research/factor-study/p0/inputs-v2/checksums.json',
    'research/factor-study/p0/inputs-v2/market.csv', 'research/factor-study/p0/inputs-v2/auction.csv',
    'research/factor-study/paired/inputs/*.parquet', 'research/factor-study/paired/inputs/days.csv',
    'research/model-lab/versions/registry.json', 'research/model-lab/versions/three-day.json',
    'research/model-lab/audit-protocol.json',
    'research/model-lab/blind/????-??-??/analyst.json', 'research/model-lab/blind/????-??-??/challenge.json',
    'research/model-lab/blind/????-??-??/seal.json', 'research/model-lab/blind/????-??-??/receipts/*.json',
    'research/model-lab/blind/????-??-??/answers/*.json', 'research/model-lab/latest.json',
    'dialogue/close.json', 'dialogue/events/????-??-??.json',
    'minute/watch.txt', 'minute/browser-watch.json', 'minute/events.csv', 'minute/quality.csv',
    'minute/????-??-??/plan.json', 'minute/????-??-??/slots/????.json',
    'minute/????-??-??/radar-base.json', 'minute/????-??-??/radar-noon.json',
    'minute/????-??-??/radar/????.json', 'minute/????-??-??/radar.json', 'minute/radar-events.csv',
    'minute/????-??-??/followup/[0-9][0-9][0-9][0-9].json', 'minute/????-??-??/quote-followup.json',
    'minute/????-??-??/check.json', 'minute/????-??-??/detail.csv',
    'minute/????-??-??/guard.jsonl',
    'ai-runs/????-??-??/*.receipt.json', 'ai-runs/????-??-??/close-*.json', 'ai-runs/????-??-??/picks.json', 'ai-runs/????-??-??/close-*.review',
)


def store():
    if paths.DATA == paths.ROOT / 'data':
        return paths.ROOT.with_name(paths.ROOT.name + '-冷备份') / '业务存档'
    return paths.DATA / 'local-backup'


def _sources():
    yield from brief.archives()
    for pattern in PATTERNS:
        yield from paths.DATA.glob(pattern)
    for file in paths.DAILY.glob('????-??-??/*'):
        if file.name in backup.DAILY | {'midday.sha256', 'rebuild_snapshot.pending'}:
            yield file
    for account in ('A1', 'A2'):
        with paper._account_dir(account):
            root = paths.PAPER
            for pattern in ('account.json', 'ledger.json', 'settled.csv', 'corrections.csv', 'hs300.csv',
                            'rejects/????-??-??.csv', 'orders/????-??-??.json', 'orders/????-??-??.receipt.json'):
                yield from root.glob(pattern)
            orders = root / 'orders'
            days = {p.name for p in (root / 'inputs').glob('????-??-??')}
            days.update(p.name[:10] for p in orders.glob('????-??-??*.json')
                        if re.fullmatch(r'\d{4}-\d\d-\d\d(?:\.receipt)?\.json', p.name))
            for day in sorted(days):
                folder = root / 'inputs' / day
                order = orders / f'{day}.json'
                try:
                    expected = None
                    if order.exists():
                        record = paper._read(order)
                        expected = record['inputs_sha256']
                        if not expected or record['order']['signal_day'] != day:
                            raise ValueError('订单日期或摘要不符')
                    elif order.with_suffix('.receipt.json').exists():
                        raise ValueError('有回执但缺订单')
                    manifest = folder / 'manifest.json'
                    names = paper._read(manifest)['files']
                    for name in names:
                        if name not in {'picks.csv', 'state.json', '复盘.md', 'holdings.csv', 'themes.csv'} and not (
                                account == 'A2' and re.fullmatch(r'k_(sh|sz)\d{6}\.md', name)):
                            raise ValueError('原件名称异常')
                    yield manifest
                    for name in names:
                        yield folder / name
                    paper._sealed(day, expected)
                except (KeyError, TypeError, OSError, ValueError) as exc:
                    raise ValueError(f'{account} {day} 资料包缺失或校验失败') from exc


def _inventory():
    files = {}
    for src in _sources():
        name = src.relative_to(paths.DATA).as_posix()
        if not src.is_file() or src.resolve() != src.absolute():
            raise ValueError(f'缺文件或不是普通文件 {name}')
        files[name] = paper._digest(src)
    if not files:
        raise ValueError('本机没有可备份的业务存档')
    if len(files.keys() & set(INCOME)) == 1:
        raise ValueError('长期研究汇总缺少全期或滚动对照')
    for name in files:
        if name.endswith('/midday.sha256'):
            proof = paths.DATA / name
            digest = files.get(name.removesuffix('.sha256') + '.csv')
            if not digest or proof.read_text('utf-8').strip() != f'{proof.parent.name} {digest}':
                raise ValueError(f'午间校验不符 {name}')
    return files


def _verify(root, files, *, objects=False):
    for name, digest in files.items():
        path = root / (digest if objects else name)
        if not path.is_file() or path.resolve() != path.absolute():
            raise ValueError(f'缺少副本 {name}')
        if paper._digest(path) != digest:
            raise ValueError(f'副本内容不符 {name}')


def _load(day):
    folder = store() / '清单'
    path = folder / f'{day}.json'
    if not path.is_file():
        raise ValueError(f'{day} 尚无本机备份')
    files = json.loads(path.read_bytes())
    if not isinstance(files, dict) or not files:
        raise ValueError('本机备份清单为空或损坏')
    for name, digest in files.items():
        rel = Path(name)
        if (not rel.parts or rel.anchor or '..' in rel.parts or ':' in name or '\\' in name
                or rel.as_posix() != name or not isinstance(digest, str) or not re.fullmatch('[a-f0-9]{64}', digest)):
            raise ValueError('本机备份清单路径或摘要异常')
    return files


def save(day):
    files = _inventory()
    folder = store() / '清单'
    objects = store() / '内容'
    previous = max(folder.glob('????-??-??.json'), default=None)
    if previous:
        missing = _load(previous.stem).keys() - files.keys()
        missing = sorted(p for p in missing if p in INCOME or p.startswith((*RESEARCH_ROOTS, 'paper/', 'paper-a2/', 'decision/D1/', 'ai_million/', 'minute/20',
                         'brief/', 'factors/', 'income-forward/', 'focus-forward/', 'p0-forward/', 'dialogue/events/',
                         'research/factor-study/p0/inputs-v2/', 'research/factor-study/paired/inputs/', 'research/model-lab/blind/'))
                         or p.endswith(('/midday.sha256', '/registration.json', '/registry.json', '/three-day.json', '/audit-protocol.json')))
        if missing:
            raise ValueError(f'原档比上次少了 {missing[0]}')
    objects.mkdir(parents=True, exist_ok=True)
    for name, digest in files.items():
        dest = objects / digest
        if not dest.exists():
            with tempfile.NamedTemporaryFile(dir=objects, delete=False) as f:
                tmp = Path(f.name)
            try:
                shutil.copyfile(paths.DATA / name, tmp)
                if paper._digest(tmp) != digest:
                    raise ValueError(f'备份过程中原件有变化 {name}')
                tmp.replace(dest)
            finally:
                tmp.unlink(missing_ok=True)
    _verify(objects, files, objects=True)
    paper._write(folder / f'{day}.json', files)
    return len(files)


def check(day):
    files = _load(day)
    current = _inventory()
    if current != files:
        name = next(p for p in sorted(files.keys() | current.keys()) if files.get(p) != current.get(p))
        raise ValueError(f'原档与清单不符 {name}')
    _verify(store() / '内容', files, objects=True)
    packs = [sum(p.startswith(root + '/inputs/') and p.endswith('/manifest.json') for p in files)
             for root in ('paper', 'paper-a2')]
    return f'{len(files)} 份文件已核，A1 原包 {packs[0]} 份，A2 原包 {packs[1]} 份'


def restore(day, target):
    files = _load(day)
    objects = store() / '内容'
    _verify(objects, files, objects=True)
    target = target.resolve()
    if target.exists() or target.is_relative_to(paths.DATA) or target.is_relative_to(store()):
        raise ValueError('请指定业务数据和备份目录以外的全新目录')
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as work:
        data = Path(work) / 'data'
        for name, digest in files.items():
            dest = data / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(objects / digest, dest)
        _verify(data, files)
        target.mkdir()
        data.rename(target / 'data')
    return len(files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['save', 'check', 'restore', 'verify'])
    parser.add_argument('day', type=date.fromisoformat)
    parser.add_argument('target', nargs='?', type=Path)
    args = parser.parse_args()
    if (args.command in ('restore', 'verify')) != bool(args.target):
        parser.error('仅 restore 和 verify 需指定隔离目录')
    try:
        if args.command == 'restore':
            print(f'已恢复并核对 {restore(args.day, args.target)} 份文件')
        elif args.command == 'verify':
            files = _load(args.day)
            _verify(args.target / 'data', files)
            print(f'恢复目录已核对 {len(files)} 份文件')
        elif args.command == 'save':
            print(f'本机已备份 {save(args.day)} 份文件')
        else:
            print(check(args.day))
    except (ValueError, OSError) as exc:
        parser.exit(1, f'本机备份待核 {exc}\n')


if __name__ == '__main__':
    main()
