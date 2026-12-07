"""所有读写位置集中在这里。"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / 'data'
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
REPORTS = ROOT / '复盘'              # 给人看的：最新.md / 最新.html / 盘中.html、<日期>.md / .html、体检.md、规则.md


def day_dir(day) -> Path:
    return DAILY / str(day)


def copy_dir() -> Path | None:
    """可选：把 最新.md、最新.html 和 盘中.html 再复制一份到这个目录（例如网盘同步文件夹），手机上看。"""
    v = os.environ.get('ASHARE_REPORT_COPY_DIR', '').strip()
    return Path(v) if v else None
