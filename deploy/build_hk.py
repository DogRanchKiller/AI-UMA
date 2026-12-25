"""从同一份源码生成香港主站、财富金融和盘前程序。只写新目录。"""
import argparse
from hashlib import sha256
from pathlib import Path
import re

from scripts import release


ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / 'deploy'
FINANCE = 'state/data/wt/finance-1217'

# 账本记录的是创建账户时的原件字节。Git 会把三份文件中的 CRLF 统一成 LF。
SPECS = {
    '模拟账户方案-2026-12-07.md': 'bf6d302df69497ea73c019a255980513850a9ce172dfd79b09f91d13ab778bf8',
    '模拟账户实现规格-2026-12-07.md': 'a12325b02edaf5af95d6b0e6de609eb786b3311dc97b077b7f917106436131e7',
    '模拟账户变更规格-2026-12-08.md': 'c5e1eb8d90a1c0a1791dc0f51dda33de43bd6e8a5809750636b9320772427d18',
    '模拟账户A2规格-2026-12-11.md': '04e03feb1cd62b056ae0452f83949bf7d273afb6f4f8179212b12deded8bbc2a',
}


def content(src):
    raw = src.read_bytes()
    if src.suffix == '.html':
        return raw
    raw = raw.replace(b'\r\n', b'\n')
    if src.name in SPECS:
        if src.name.startswith('模拟账户变更'):
            lines = raw.splitlines(keepends=True)
            for n in (55, 86, 166, 195, 231):
                lines[n-1] = lines[n-1].replace(b'\n', b'\r\n')
            raw = b''.join(lines)
        elif not src.name.startswith('模拟账户A2'):
            raw = raw.replace(b'\n', b'\r\n')
        if sha256(raw).hexdigest() != SPECS[src.name]:
            raise ValueError(f'模拟规格原件不符：{src.name}')
    elif src.suffix in ('.cmd', '.ps1'):
        raw = raw.replace(b'\n', b'\r\n')
    return raw


def wealth_guide(wealth):
    """财富覆盖版保留自己的说明，共用文件从主站指南同步新增章节。"""
    guide = content(wealth['docs/模块.md']).decode('utf8')
    shared = content(ROOT/'docs/模块.md').decode('utf8')
    headings = set(guide.splitlines())
    for section in re.split(r'(?m)(?=^## `)', shared):
        title = section.partition('\n')[0]
        if title.startswith('## `') and title not in headings and 'ashare/'+title[4:-1] in wealth:
            guide += '\n' + section.rstrip() + '\n'
    return guide.encode('utf8')


def build(dest):
    common = {name: ROOT/name for name in release.source_files(ROOT)}
    common['scripts/run_background.pyw'] = ROOT/'scripts/run_background.pyw'
    common['docs/趋势研究.md'] = ROOT/'docs/趋势研究.md'
    # 历史研究重放和 R21 登记校验需要各轮原始规格。
    for spec in (ROOT/'docs').glob('*R[0-9]*.md'):
        common['docs/'+spec.name] = spec
    for name in SPECS:
        if 'docs/'+name not in common:
            raise ValueError(f'缺模拟规格：{name}')
    overlay = DEPLOY/'wealth'
    # 财富程序使用自己的简报与页面协议。主站专有的页面和测试随 app 交付。
    main_only = {'ashare/assets/brief-worker.js', 'ashare/assets/site-twilight.css',
                 'ashare/assets/twilight.css', 'ashare/assets/twilight.js', 'ashare/assets/brief-changes.js',
                 'ashare/daily_picks.py', 'ashare/pick_rank.py', 'ashare/web_picks.py', 'ashare/assets/pick_rank.json',
                 'tests/test_daily_picks.py',
                 'ashare/value_review.py', 'tests/test_brief_changes.py',
                 'tests/test_value_review.py'}
    wealth = {n: p for n,p in common.items() if n not in main_only}
    wealth.update({n: overlay/n for n in release.source_files(overlay)})
    # 研究页只读重放和决策页账本检查使用同一版接口，财富自选股仍用 journal-core。
    wealth['ashare/assets/journal.js'] = common['ashare/assets/journal.js']
    sources = {'app/'+n: p for n,p in common.items()}
    sources.update({FINANCE+'/'+n: p for n,p in wealth.items()})
    sources.update({'preopen/app/'+n: p for n,p in common.items()})
    # 观察端从另一台机器运行，恢复旧备份时也需同版金融索引模块。
    for name in ('hk_probe.py', 'hk_preopen.py', 'hk_runtime.py', 'hk_backup.py', 'hk_recovery.py', 'hk_wealth.py', 'observer.py', 'recover_hk.py',
                 'hk_pages.py', 'hk_git.py', 'hk_repos.py', 'hk_schedule.py', 'install_hk.py', 'wealth/ashare/finance_db.py',
                 'test_observer.py', 'test_hk_repos.py', 'test_preopen_status.py', 'test_hk_pages.py',
                 'wechat_hk.py', 'wealth/ashare/brief.py', 'test_hk_schedule.py', 'test_recover_hk.py',
                 'test_hk_recovery.py', 'test_wechat_hk.py'):
        sources['app/deploy/'+name] = DEPLOY/name
    sources['app/docs/完整项目部署.md'] = ROOT/'docs/完整项目部署.md'
    discussion = 'docs/模拟账户完善讨论-2026-12-07.md'
    sources['preopen/app/'+discussion] = ROOT/discussion
    sources.update({p.name: p for p in DEPLOY.glob('hk_*.py') if p.name != 'hk_preopen.py'})
    sources.update({'bin/git': DEPLOY/'hk_git.py', 'reader/preopen.html': DEPLOY/'reader/preopen.html',
                    'preopen/hk_preopen.py': DEPLOY/'hk_preopen.py', 'wechat/wechat_hk.py': DEPLOY/'wechat_hk.py',
                    'app/runtime-versions.txt': DEPLOY/'runtime-versions.txt'})
    dest.mkdir(parents=True, exist_ok=False)
    for name, source in sources.items():
        target = dest/name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(wealth_guide(wealth) if name == FINANCE+'/docs/模块.md' else content(source))
    (dest/'bin/git').chmod(0o700)
    manifest = release.files(dest)
    release.write(dest/'program.json', manifest)
    print(len(common), '主站文件，', len(wealth), '财富金融文件，合计', len(manifest), release.key(manifest))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    build(parser.parse_args().directory)
