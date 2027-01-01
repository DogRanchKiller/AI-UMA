"""所有读写位置集中在这里。"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 源码、规格留在 ROOT；独立运行目录只放可变数据，更新程序时可以整目录替换代码。
HOME = ROOT
if 'ASHARE_HOME' in os.environ:
    HOME = Path(os.environ['ASHARE_HOME'].strip())
    if not HOME.is_absolute() or HOME.resolve() == ROOT:
        raise ValueError('ASHARE_HOME 要用项目根目录以外的绝对路径；本机默认运行请取消该变量')
    HOME = HOME.resolve()
INBOX = HOME / 'inbox' if HOME != ROOT else None
# 独立副本和本机并跑时，即使副本已有线上配置，也不能向同一个站点或备份库写入。
PUSH_ENABLED = HOME == ROOT or (HOME / 'publish_enabled').is_file()
DATA = HOME / 'data'
PAPER = DATA / 'paper'
BARS = DATA / 'bars.csv.gz'          # 主板个股不复权日线 + 复权因子，每天收盘追加
DAILY = DATA / 'daily'               # 每个交易日一个目录：快照、四个池子、名单、摘要
PICKS = DATA / 'picks.csv'           # 历次名单（每天覆盖当天的行）
TRACK = DATA / 'track.csv'           # 名单事后表现，每次收盘重算
SEED = DATA / 'raw' / 'baostock_raw_v1'  # 2019 起的 BaoStock 不复权日线，用来起步和做体检
LOG = DATA / 'run.log'
NOTES = DATA / 'notes.json'          # agent 写的点评，只留最近一天
SITE = DATA / 'site'                 # 线上页仓库的本地副本（GitHub Pages）
SITE_KEY = DATA / 'site_key.json'    # 线上页密码派生出的密钥和盐，不存密码本身
REPORTS = HOME / '复盘'              # 给人看的：最新.md / 最新.html / 盘中.html、<日期>.md / .html、体检.md、规则.md


def core_only() -> bool:
    return HOME != ROOT and (HOME / 'core_only_enabled').is_file()


def private_jobs() -> bool:
    """独立目录单独启用研究和巡检，和正式发布开关无关。"""
    return HOME == ROOT or (HOME / 'private_jobs_enabled').is_file()


def enabled(feature: str) -> bool:
    """独立实例逐项授权，发布站点不连带开通其他业务。"""
    return HOME == ROOT or (HOME / f'{feature}_enabled').is_file()


def research_jobs() -> bool:
    """正式实例明确授权后才允许盘前更新和研究封存。"""
    return not core_only() and private_jobs() and enabled('formal') and enabled('research_jobs')


def unified() -> bool:
    return core_only() and private_jobs() and all(enabled(k) for k in ('formal', 'independent', 'unified'))


def day_dir(day) -> Path:
    return DAILY / str(day)


def paused(day) -> bool:
    """香港接管记录里登记过的停采日，且当天确实没有任何收盘原件。"""
    if HOME == ROOT:
        return False
    try:
        days = json.loads((HOME.parent/'handover.json').read_bytes()).get('paused_sessions') or []
    except FileNotFoundError:
        return False
    folder = day_dir(day)
    return str(day) in days and not any(
        (folder/name).exists() for name in ('market.csv', 'summary.json', 'picks.csv', 'published.txt'))


def copy_dir() -> Path | None:
    """可选：把 最新.md、最新.html 和 盘中.html 再复制一份到这个目录（例如网盘同步文件夹），手机上看。"""
    if HOME != ROOT:
        return None
    v = os.environ.get('ASHARE_REPORT_COPY_DIR', '').strip()
    return Path(v) if v else None
