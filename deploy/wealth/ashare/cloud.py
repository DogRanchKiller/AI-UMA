"""为另一台机器准备程序和运行数据；在独立目录离线核对迁移结果。"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import platform
import re
import sys
import tarfile
import tempfile
from datetime import date, datetime, timedelta
from importlib import metadata
from pathlib import Path

from . import board, daily, paths

APP = ('requirements.txt', 'ashare/*.py', 'ashare/lab/*.py', 'ashare/assets/*.css', 'ashare/assets/*.js',
       'ashare/assets/allocation.json', 'ashare/assets/company.json', 'ashare/assets/wealth-push.webmanifest',
       'ashare/assets/pick_rank.json', 'ashare/assets/research-rounds.json',
       'deploy/systemd/ashare*.timer', 'deploy/systemd/ashare*.service',
       'docs/双环境运行.md', 'docs/仓位退出对照实验规格.md', 'docs/模拟账户方案-2026-12-07.md',
       'docs/模拟账户实现规格-2026-12-07.md', 'docs/模拟账户变更规格-2026-12-08.md',
       'docs/模拟账户A2规格-2026-12-11.md')
STATE = ('bars.csv.gz', 'bar_repair.json', 'checkup_total.csv', 'checkup_trades.csv.gz', 'rules.csv', 'rules_trend.csv',
         'regime-verdict.json', 'theme_study_20261204.csv', 'position_study/summary.csv', 'position_study/报告.md',
         'recs/????-??-??.json', 'themes/????-??-??.csv', 'themes/????-??-??_blocks.csv',
         'factors/*/registration.json', 'factors/*/history.json', 'factors/*/????-??-??.json',
         'research/factor-study/quality/visible.csv.gz', 'research/factor-study/dividends/events.csv.gz',
         'research/factor-study/dividends/gbbq-format.bin', 'research/factor-study/dividends/baostock-listed.csv',
         'research/model-lab/sources/bao/????-??-??.csv', 'research/model-lab/sources/csrc/????-??-??.csv',
         'research/model-lab/sources/cninfo/????-??-??.json', 'research/lens-identity/????-??-??.json',
         'research/flow_257/ftshare/????-??-??-????.json.gz', 'research/d1-3m-20261211/news/????-??-??-*.json',
         'research/d1-3m-20261211/bao/????????.json', 'research/d1-3m-20261211/reports/????????.json',
         'research/d1-3m-20261211/sina/????????.json')
PERSONAL = ('minute/watch.txt', 'minute/browser-watch.json', 'user_picks/receipts.jsonl',
            'user_picks/files/ashare-picks-*.json', 'user_picks/duel/????-??-??/*.json',
            'minute/????-??-??/plan.json', 'minute/????-??-??/slots/????.json',
            'minute/????-??-??/check.json', 'minute/????-??-??/detail.csv', 'minute/events.csv', 'minute/quality.csv')
PAPER = ('account.json', 'ledger.json', 'hs300.csv', 'settled.csv', 'corrections.csv',
         'orders/????-??-??.json', 'orders/????-??-??.receipt.json', 'rejects/????-??-??.csv',
         'inputs/????-??-??/manifest.json', 'inputs/????-??-??/picks.csv', 'inputs/????-??-??/state.json',
         'inputs/????-??-??/复盘.md', 'inputs/????-??-??/holdings.csv', 'inputs/????-??-??/themes.csv',
         'inputs/????-??-??/k_????????.md')


def _state_files(personal, *, research=False):
    from . import backup, brief, local_backup, overseas

    # 只复用业务备份中明确允许迁移的研究类别，分钟和浏览器选择不在其中。
    allowed = ('backup-receipts/', 'decision/', 'income-forward/', 'focus-forward/', 'p0-forward/', 'position_study/',
               'automation/????-??-??-noon.txt', 'automation/????-??-??-close.txt',
               'dialogue/close.json', 'dialogue/events/',
               'research/method-study.json', 'research/factor-study/', 'research/model-lab/')
    yield from brief.archives()
    patterns = [*backup.FILES, *STATE, *(p for p in local_backup.PATTERNS if p.startswith(allowed))]
    patterns.extend(('scorecard/scorecard.json', 'scorecard/成绩单.md'))
    for path in (paths.DATA/'mainline').glob('*/*'):
        folder = path.parent.name
        if folder == 'objects':
            allowed_name = re.fullmatch(r'[0-9a-f]{64}', path.name)
        else:
            allowed_name = re.fullmatch(r'\d{4}-\d\d-\d\d', folder) and re.fullmatch(
                r'(?:\d{4}|status(?:-\d{12})?|audit|repairs)\.json', path.name)
        if allowed_name and path.is_file():
            yield path
    patterns.extend(f'overseas/{symbol}.csv' for symbol in overseas._MARKETS)
    patterns.append(f'overseas/{overseas._US_SNAPSHOT}')
    if research:
        patterns.extend(p for p in local_backup.RESEARCH if p.endswith('/scan.json') or
                        p.startswith(('scout-reviews/', 'research-evidence/', 'supplement-close/')))
        for name in ('AI研究.html', '????-??-??-事后复盘.html'):
            yield from paths.REPORTS.glob(name)
    if personal:
        patterns.extend(PERSONAL)
        patterns.extend(local_backup.RESEARCH)
        # 因子页内嵌已揭晓的个人对账归因，默认包只带研究登记和非个人缓存。
        for name in ('分钟核对.md', '盘中变化.md', '因子研究.html'):
            yield from paths.REPORTS.glob(name)
    for account in ('paper', 'paper-a2'):
        patterns.extend(f'{account}/{p}' for p in PAPER)
    for pattern in patterns:
        for path in paths.DATA.glob(pattern):
            if not personal and pattern.startswith('decision/D1/book/'):
                book = json.loads(path.read_bytes())
                if (any('人工锁定' in row['groups'] for row in book['cohorts']) or
                        any(row['group'] == '人工锁定' for row in book['results'])):
                    raise ValueError(f'{path.name} D1 含个人对照，停止迁移')
            yield path
    daily_files = backup.DAILY | {'extra.html', 'extra.md', 'midday.sha256', 'rebuild_snapshot.pending'}
    for path in paths.DAILY.glob('????-??-??/*'):
        if path.name in daily_files:
            yield path
    for path in paths.SEED.glob('*.csv'):
        if board.is_main(path.stem) or path.stem in ('sh000001', 'sh000300', 'sh000852', 'sh000905'):
            yield path
    for name in ('????-??-??', '最新', '体检', '规则', '模拟', '发现', '明日'):
        for ext in ('html', 'md'):
            yield from paths.REPORTS.glob(f'{name}.{ext}')
    for name in ('个股分析.html', '模型研究.md'):
        yield from paths.REPORTS.glob(name)


def _check_state():
    from . import automation, bars, paper, track, web

    day = daily._live_batch()[0]
    if not day or (paths.day_dir(day) / 'published.txt').read_text('utf-8') != '已发布':
        raise ValueError('最新复盘未完成，不能接管')
    for file in (paths.PICKS, paths.TRACK, daily.INFO, paths.REPORTS / f'{day}.md', paths.REPORTS / '最新.md'):
        if not file.is_file():
            raise ValueError(f'缺文件：{file.name}')
    template = (paths.REPORTS / f'{day}.html').read_text('utf-8')
    if template.count(web.AUCTION_SLOT) != 1:
        raise ValueError('日期版缺竞价插入位置')
    if day not in bars.dates(bars.load()) or not any(board.is_main(p.stem) for p in paths.SEED.glob('*.csv')):
        raise ValueError('缺当日日线或历史起步数据')
    data, _ = daily._live_payload()
    # 恢复沿用已发布的复盘；日期版和最新版可能同时漏传跟踪汇总。
    covered, detail = automation._tracking_coverage(day)
    if not covered:
        raise ValueError(f'跟踪账与历次名单不符：{detail}')
    expected = f'当前 {track.load_picks(paths.TRACK).date.nunique()} 个名单日'
    # _live_payload 已核最新版网页只多晚间补充或竞价段。
    for name in (f'{day}.html', f'{day}.md', '最新.md'):
        text = template if name.endswith('.html') else (paths.REPORTS / name).read_text('utf-8')
        if expected not in text:
            raise ValueError(f'{name} 跟踪汇总不符，应为「{expected}」')
    for account in ('A1', 'A2'):
        with paper._account_dir(account):
            orders = paper._orders()
            config = paths.PAPER / 'account.json'
            if config.is_file() or orders:
                for name, digest in json.loads(config.read_text('utf-8'))['spec_sha256'].items():
                    if paper._digest(paths.ROOT / 'docs' / name) != digest:
                        raise ValueError(f'{account} 规格原件不符：{name}')
                for order in orders:
                    paper._sealed(order['order']['signal_day'], order['inputs_sha256'])
                print(f'{account}：规格及 {len(orders)} 笔锁单对应的资料包校验通过')
    return data


EXTRA_APP = ('README.md','LICENSE','docs/模块.md','docs/RETROSPECTIVE.md','pytest.ini','conftest.py',
             'scripts/*.py','scripts/*.cmd','scripts/*.ps1','scripts/run_background.pyw','deploy/replay_settlement.py',
             'deploy/hk_recovery.py','deploy/hk_schedule.py','deploy/hk_probe.py','deploy/observer.py',
             'deploy/hk_runtime.py','deploy/hk_preopen.py','deploy/recover_hk.py','deploy/hk_book_proof.py',
             'docs/趋势研究.md','docs/*R[0-9]*.md',
             'tests/*.py','tests/clock_vm.cjs','tests/wealth-push.test.cjs',
             'tests/data/ths_20261204/*.json','tests/data/ths_20261204/*.csv','deploy/*.cron')
RESEARCH = ('long-audit/identity','long-audit/indices','long-audit/entries','long-audit/ranks','long-audit/paths',
            'factor-study/quality','factor-study/dividends','factor-study/income','factor-study/lists',
            'factor-study/lots','factor-study/market','factor-study/p0','factor-study/paired','factor-study/panel',
            'factor-study/pullback','flow_257','d1-3m-20261211')


def _dependencies():
    # 研究模型虽为可选项，复制已有运行环境时也必须对齐。xtquant 仅供有券商客户端的本机探针。
    packages = ('numpy','pandas','requests','baostock','pytest','pyarrow','scikit-learn','lightgbm',
                'threadpoolctl','scipy','joblib','python-dateutil','six','urllib3','certifi','charset-normalizer',
                'idna','packaging','pluggy','iniconfig','pygments')
    return {name:metadata.version(name) for name in packages}


def _history_files():
    for pattern in ('brief/industry/????-??-??.json','brief/value/????-??-??/*.json','brief/value/????-??-??/latest.txt',
                    'research/model-lab/sources/*/index.json', 'research/model-lab/sources/csrc/????-??-??.pdf',
                    'research/long-audit/indices/sha256.txt', 'research/factor-study/dividends/gbbq.zip',
                    'ai-runs/????-??-??/*.receipt.json', 'ai-runs/????-??-??/close-*.json', 'ai-runs/????-??-??/picks.json', 'ai-runs/????-??-??/close-*.review'):
        yield from paths.DATA.glob(pattern)
    for name in RESEARCH:
        for path in (paths.DATA/'research'/name).rglob('*'):
            if path.suffix in {'.csv','.gz','.bin','.parquet','.md','.json'} and path.is_file():
                yield path
    for name in ('因子库研究.md','扩样研究.md','D1新旧规则三个月对照-2026-12-11.md'):
        yield from paths.REPORTS.glob(name)


def _minutes(work):
    from . import decision_sim, paper, report
    for file in sorted(paths.DATA.glob('minute/????-??-??/plan.json')):
        folder = file.parent
        day = folder.name
        plan = paper._read(file)
        if plan['day'] != day:
            raise ValueError(f'{day} 分钟计划错日')
        source = plan['source']
        if source == '当天竞价对照':
            picks = paths.day_dir(day)/'auction_picks.csv'
        elif source.endswith(' 四榜') and str(date.fromisoformat(source[:10])) < day:
            picks = paths.day_dir(source[:10])/'picks.csv'
        elif not source:
            picks = None
        else:
            raise ValueError(f'{day} 无法核对分钟来源')
        listed = {r['code'] for r in paper._rows(picks) if r['list'] in report.AUCTION_LISTS} if picks else set()
        allowed = listed | set(decision_sim.watch(day))
        kept = sorted(set(plan['codes']) & allowed)
        # 即便关注代码恰好在四榜，也不保留用户排序、浏览器标记和交接时间。
        out = work/'data'/'minute'/day
        clean = {k:plan[k] for k in ('day','source','reconstructed','confirmed_by') if k in plan}
        clean.update(codes=kept, extra=len(set(kept)-listed))
        paper._write(out/'plan.json',clean)
        yield out/'plan.json'
        mixed = set(plan['codes']) - allowed
        for slot in folder.glob('slots/????.json'):
            raw = slot.read_bytes()
            data = json.loads(raw)
            if data['day'] != day or data['minute'].replace(':','') != slot.stem:
                raise ValueError(f'{day} 分钟档错时 {slot.name}')
            target = out/'slots'/slot.name
            # 金融查询按原件字节核对来源。仅纯公开计划且无需删字段、删行时保留原件。
            if (not mixed and not plan.keys()-clean.keys() and data.keys()=={'day','minute','source','rows'}
                    and data['rows'].keys()<=set(kept)):
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_bytes(raw)
            else:
                data['rows'] = {c:data['rows'][c] for c in kept if c in data['rows']}
                paper._write(target,{k:data[k] for k in ('day','minute','source','rows')})
            yield target
        # 分组的补集可以反推出个人自选，混合时不得连分组、事件和通知一起照搬。
        if mixed and (folder/'radar-base.json').exists():
            # 只保留真实轮巡报价；分组、回放须在隔离端按公开范围重算，不能还原个人补集。
            for src in folder.glob('radar/????.json'):
                slot = paper._read(src)
                if slot['day'] != day or slot['minute'].replace(':','') != src.stem:
                    raise ValueError(f'{day} 轮巡档错时 {src.name}')
                target = out/'radar'/src.name
                paper._write(target,{k:slot[k] for k in ('day','minute','source','rows')})
                yield target
            print(f'{day} 混合个人范围：未迁移原分组，轮巡覆盖待核')
        if not mixed:
            for pattern in ('radar.json','radar-base.json','radar-noon.json','radar/????.json'):
                for src in folder.glob(pattern):
                    value = paper._read(src)
                    if value.get('day') != day or 'browser' in value:
                        raise ValueError(f'{day} 轮巡数据待核')
                    if src.name == 'radar.json' and any(not row.get('outside') and c not in allowed
                                                        for c,row in value['stocks'].items()):
                        raise ValueError(f'{day} 回放含未核范围')
                    target = out/src.relative_to(folder)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(src.read_bytes())
                    yield target
        print(f'{day} 非个人分钟计划 {len(kept)} 只，排除 {len(mixed)} 只')


def _manifest(archive, day, entries):
    deps = _dependencies()
    content = ''.join(f'{name}=={version}\n' for name,version in sorted(deps.items())).encode()
    name = 'app/runtime-versions.txt'
    item = tarfile.TarInfo(name)
    item.size = len(content)
    archive.addfile(item,io.BytesIO(content))
    entries[name] = hashlib.sha256(content).hexdigest()
    app = {k:v for k,v in entries.items() if k.startswith('app/')}
    version = hashlib.sha256(json.dumps(app,sort_keys=True).encode()).hexdigest()
    doc = dict(day=day,version=version,python=platform.python_version(),dependencies=deps,files=entries)
    content = json.dumps(doc,ensure_ascii=False,sort_keys=True,indent=1).encode()
    item = tarfile.TarInfo('manifest.json')
    item.size = len(content)
    archive.addfile(item,io.BytesIO(content))
    print(f'版本 {version}，程序 {len(app)}，业务 {len(entries)-len(app)}')


def pack(personal=False, *, release=False, research=False):
    data = _check_state()
    folder = paths.DATA / 'cloud'
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / f'ashare-{datetime.now():%Y%m%d-%H%M%S-%f}.tar.gz'
    app = (path for pattern in APP + (EXTRA_APP if release else ()) for path in paths.ROOT.glob(pattern))
    with tempfile.TemporaryDirectory(dir=folder) as work, tarfile.open(file.with_suffix('.partial'), 'x:gz', compresslevel=1) as archive:
        sources = [('app', paths.ROOT, app), ('state', paths.HOME, _state_files(personal, research=research))]
        if release:
            sources.extend([('state',paths.HOME,_history_files()),('state',Path(work),_minutes(Path(work)))])
        entries = {}
        for prefix, root, files in sources:
            for src in files:
                dest = prefix + '/' + src.relative_to(root).as_posix()
                if dest in entries:
                    continue
                if not src.is_file() or src.resolve() != src:
                    raise ValueError(f'迁移源不是普通文件：{dest}')
                before = src.stat()
                entries[dest] = hashlib.sha256(src.read_bytes()).hexdigest() if release else ''
                archive.add(src, arcname=dest, recursive=False)
                if src.stat().st_mtime_ns != before.st_mtime_ns:
                    raise ValueError(f'备份期间文件变化：{dest}')
        if release:
            _manifest(archive,data['day'],entries)
    file.with_suffix('.partial').rename(file)
    with file.open('rb') as f:
        print(f'最近复盘 {data["day"]}，私有迁移包：{file}')
        print(f'SHA256  {hashlib.file_digest(f, "sha256").hexdigest()}')
    return file


def restore(file, target, digest):
    if target.exists():
        raise ValueError('请使用全新恢复目录')
    with file.open('rb') as f:
        if hashlib.file_digest(f,'sha256').hexdigest() != digest:
            raise ValueError('整包 SHA256 不符')
    target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp, tarfile.open(file) as archive:
        root = Path(temp)/'release'
        archive.extractall(root,filter='data')
        doc = json.loads((root/'manifest.json').read_bytes())
        files = {p.relative_to(root).as_posix():p for p in root.rglob('*') if p.is_file()}
        files.pop('manifest.json')
        if files.keys() != doc['files'].keys():
            raise ValueError('恢复文件与清单的范围不符')
        for name,src in files.items():
            if hashlib.sha256(src.read_bytes()).hexdigest() != doc['files'][name]:
                raise ValueError(f'恢复摘要不符：{name}')
        root.rename(target)
    print(f"恢复 {doc['day']} 共 {len(files)} 份，版本 {doc['version']}")


def _verify_state():
    from . import minute

    if paths.PUSH_ENABLED:
        raise ValueError('只在独立试跑目录自检：指定 ASHARE_HOME，且不要启用 publish_enabled')
    if datetime.now().astimezone().utcoffset() != timedelta(hours=8):
        raise ValueError('进程未使用北京时间。Windows 请取消 TZ 并使用系统北京时间；Linux 请设置 TZ=Asia/Shanghai')
    data = _check_state()
    manifest = paths.ROOT.parent/'manifest.json'
    if manifest.is_file() and paths.ROOT.name == 'app':
        doc = json.loads(manifest.read_bytes())
        if doc['dependencies'] != _dependencies() or platform.python_version_tuple()[:2] != tuple(doc['python'].split('.')[:2]):
            raise ValueError('运行依赖与版本清单不符')
        if data['day'] != doc['day']:
            raise ValueError('当前批次已不同于恢复清单')
        for name,digest in doc['files'].items():
            if name.startswith('app/') and hashlib.sha256((manifest.parent/name).read_bytes()).hexdigest() != digest:
                raise ValueError(f'程序版本不符：{name}')
        print('运行依赖和程序已核',doc['version'])
    paths.INBOX.mkdir(exist_ok=True)
    print(f'离线核对通过：{data["day"]}，名单 {len(data["lists"])} 行，分钟计划 {len(minute.SLOTS)} 档')
    print(f'试跑报告：{paths.REPORTS}；发布和远端备份关闭')
    return data['day']


def _trial_pages(*, archive_day=None):
    daily.write_history_page(local_only=True)
    # 历史和研究栏目均参与盘中页版本计算，须按重建后的实际内容取摘要。
    data, pages = daily._live_payload()
    daily._write_hubs(data, pages)
    daily.write_local_live(data, record=archive_day is None)
    if archive_day and not (paths.DATA/'brief'/f'{archive_day}.json').exists():
        from . import brief, sources
        # 只补隔离副本的派生简报，保留真实生成时间和已有行业原档。
        batch = data.get('brief')
        if batch and data['day'] == archive_day:
            market = sources.saved_table(paths.day_dir(archive_day)/'market.csv', require_date=True)
            brief.record(dict(batch, changes={}), market, daily._write_text, date.fromisoformat(archive_day))
            if (paths.DATA/'brief'/f'{archive_day}.json').is_file():
                print(f'{archive_day} 简报由同日资料离线重建，非事前记录')


def verify():
    _verify_state()
    _trial_pages()


def rebuild():
    """仅对私有隔离副本，离线恢复由原档生成的派生文件。"""
    _rebuild(archive=False)


def _rebuild(*, archive):
    from . import automation, daily_picks, minute, web_radar
    if not paths.private_jobs() or paths.PUSH_ENABLED:
        raise ValueError('仅允许在已启用私有研究的隔离副本重建')
    day = _verify_state()
    if archive:
        from .lab.__main__ import refresh, version
        report = json.loads((paths.DATA/'research/model-lab/latest.json').read_bytes())
        if report['day'] != day:
            raise ValueError('封存的模型研究日期与收盘档不符')
        previous = report['version']
        del report
        current = version()
        if previous != current:
            print('隔离重算模型',previous,'→',current,flush=True)
            print(refresh(expected_day=day),flush=True)
    for plan in sorted(paths.DATA.glob('minute/????-??-??/plan.json')):
        if plan.parent.name <= day:
            result = minute.check(date.fromisoformat(plan.parent.name))
            if not result:
                raise ValueError(f'{plan.parent.name} 分钟原档无法核对')
            print(f"{result['day']} 分钟有效 {result['valid']}/{result['expected']}")
    if not daily.write_factor_page(print) or not daily.write_discover_page(print):
        raise ValueError('研究或发现页面重建失败')
    web_radar.write(paths.DATA/'minute')
    daily_picks.write()
    _trial_pages(archive_day=day if archive else None)
    issues = automation._audit(day,False,archive=archive)
    print(f'{day} 隔离报告已生成，业务待核：'+('、'.join(issues) or '无'))


def main(argv=None):
    p = argparse.ArgumentParser(prog='python -m ashare.cloud', description=__doc__)
    commands = p.add_subparsers(dest='cmd', required=True)
    bundle = commands.add_parser('pack', help='按白名单生成本机私有迁移包')
    bundle.add_argument('--with-picks', action='store_true', help='另带个人锁定文件、对账记录、自选和分钟存档')
    commands.add_parser('verify', help='在独立试跑目录检查存档、重出历史和盘中页')
    commands.add_parser('rebuild', help='在隔离恢复目录离线重出分钟、消息、研究和自动运行报告')
    release = commands.add_parser('release',help='完整私有冷备，含测试、运行版本及非个人分钟历史')
    for command in (bundle, release):
        command.add_argument('--with-research', action='store_true', help='另带扫描、研究证据、事后复盘及研究页')
    recovery = commands.add_parser('restore',help='核对整包及逐文件摘要并还原至新目录')
    recovery.add_argument('file',type=Path)
    recovery.add_argument('target',type=Path)
    recovery.add_argument('sha256')
    args = p.parse_args(argv)
    try:
        if args.cmd == 'pack':
            pack(args.with_picks, research=args.with_research)
        elif args.cmd == 'release':
            pack(release=True, research=args.with_research)
        elif args.cmd == 'restore':
            restore(args.file,args.target,args.sha256)
        elif args.cmd == 'rebuild':
            rebuild()
        else:
            verify()
    except (daily.Skip, OSError, ValueError, KeyError, RuntimeError, tarfile.TarError) as exc:
        print(f'云端准备失败：{exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
