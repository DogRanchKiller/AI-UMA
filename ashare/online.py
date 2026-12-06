"""线上盘中页：GitHub Pages 上的一个公开仓库，手机随时能打开。

页面代码是公开的；名单、上一个交易日的情绪和点评用密码加密成 data.json，浏览器里输对密码才解得开，
别人打开只看到密码框。只用标准库：PBKDF2-HMAC-SHA256 从密码派生密钥，HMAC-SHA256 做流加密和校验，
和页面里的解密（live.SCRIPT 的 unseal）一一对应。

本机只存派生出的密钥（paths.SITE_KEY），不存密码。仓库的本地副本在 paths.SITE，盘后复盘、早盘竞价、
写完点评时各提交一次并推送；远端有新提交时先同步再推一次，失败记日志，不影响复盘。
"""
from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
from datetime import datetime

from . import live, paths, run_status

REPO = 'https://github.com/DogRanchKiller/ashare-live.git'   # 可用环境变量 ASHARE_SITE_REPO 换一个
ITER = 600_000
MIN_LEN = 8


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode('ascii')


def _hmac(key: bytes, msg: bytes) -> bytes:
    return hmac.new(key, msg, hashlib.sha256).digest()


def seal(key: bytes, plain: bytes) -> dict:
    """密文 = 明文 XOR HMAC(enc, nonce‖块号)；tag = HMAC(mac, nonce‖密文)。enc、mac、iv 由 key 各派生一个。

    nonce 由明文算出（HMAC(iv, 明文) 的前 16 字节）：内容没变时 data.json 一字不差，不会多出空提交；
    内容变了 nonce 跟着变，不同的明文不会共用一个 nonce。
    """
    enc, mac, iv = (_hmac(key, k) for k in (b'enc', b'mac', b'iv'))
    nonce = _hmac(iv, plain)[:16]
    stream = b''.join(_hmac(enc, nonce + i.to_bytes(4, 'big')) for i in range((len(plain) + 31) // 32))
    ct = bytes(a ^ b for a, b in zip(plain, stream))
    return {'nonce': _b64(nonce), 'data': _b64(ct), 'tag': _b64(_hmac(mac, nonce + ct))}


def set_password(ask=getpass.getpass) -> None:
    pw = ask(f'线上页的密码（至少 {MIN_LEN} 位，输入时不显示）：')
    if len(pw) < MIN_LEN:
        raise ValueError(f'密码太短，至少要 {MIN_LEN} 位')
    if ask('再输一遍：') != pw:
        raise ValueError('两次输入的不一样')
    salt = secrets.token_bytes(16)
    key = hashlib.pbkdf2_hmac('sha256', pw.encode('utf-8'), salt, ITER)
    paths.SITE_KEY.parent.mkdir(parents=True, exist_ok=True)
    tmp = paths.SITE_KEY.with_name(paths.SITE_KEY.name + '.tmp')
    tmp.write_text(json.dumps({'salt': _b64(salt), 'iter': ITER, 'key': _b64(key)}), encoding='utf-8')
    os.replace(tmp, paths.SITE_KEY)


def _remote() -> str:
    return os.environ.get('ASHARE_SITE_REPO', '').strip() or REPO


def url() -> str:
    """仓库对应的 GitHub Pages 网址；不是 GitHub 仓库时为空。"""
    m = re.fullmatch(r'https://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?', _remote())
    return f'https://{m[1].lower()}.github.io/{m[2]}/' if m else ''


def _last_line(text: str) -> str:
    lines = [s.strip() for s in (text or '').splitlines() if s.strip()]
    return lines[-1][:300] if lines else '没有输出'


def _git(*args, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess:
    # 计划任务里没人能点登录窗口：不弹窗、不等输入，凭据用 Git 凭据管理器里存着的
    env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GCM_INTERACTIVE': 'never', 'LC_ALL': 'C'}
    r = subprocess.run(['git', *args], cwd=paths.SITE, env=env, capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=timeout)
    if check and r.returncode:
        raise subprocess.SubprocessError(f'git {args[0]}：{_last_line(r.stderr or r.stdout)}')
    return r


def publish(data: dict, log, pages: dict | None = None) -> bool:
    """加密写进仓库副本，提交并推送。没设密码就不发；出错只记日志，不抛出。返回是否推送成功。

    pages：页面名 → 整页 HTML（复盘、历史、体检、规则），用同一把钥匙加密成 pages.json，线上页点开对应栏目时才取。
    """
    def finished(result, msg):
        log(msg)
        try:
            run_status.record('online', result, msg)
        except Exception as exc:
            log(f'记录线上状态失败：{exc}')
        return result == 'ok'

    if not paths.SITE_KEY.exists():
        return finished('skip', '线上页没设密码，没有更新（设密码：python -m ashare password）')
    try:
        k = json.loads(paths.SITE_KEY.read_text(encoding='utf-8'))
        key = base64.b64decode(k['key'])

        def box(obj) -> str:
            plain = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            return json.dumps({'v': 1, 'salt': k['salt'], 'iter': k['iter'], **seal(key, plain)}) + '\n'
        if not (paths.SITE / '.git').exists():
            paths.SITE.mkdir(parents=True, exist_ok=True)
            _git('init', '-q', '-b', 'main')
            _git('remote', 'add', 'origin', _remote())
        files = {'index.html': live.page(online=True), 'data.json': box(data), '.nojekyll': ''}
        if pages:
            files['pages.json'] = box(pages)
        for name, body in files.items():
            (paths.SITE / name).write_text(body, encoding='utf-8', newline='\n')
        _git('add', '--', *files)
        if _git('diff', '--cached', '--quiet', check=False).returncode:
            _git('commit', '-q', '-m', f'更新 {datetime.now():%m-%d %H:%M}')
        push = ('push', '--porcelain', '-q', 'origin', 'main')
        r = _git(*push, check=False, timeout=180)
        behind = ('\t[rejected] (fetch first)', '\t[rejected] (non-fast-forward)')
        if r.returncode and any(line.startswith('!\t') and line.endswith(behind) for line in r.stdout.splitlines()):
            _git('fetch', 'origin', 'main', timeout=180)
            try:
                _git('rebase', 'origin/main')
            except subprocess.SubprocessError:
                if any((paths.SITE / '.git' / d).exists() for d in ('rebase-merge', 'rebase-apply')):
                    _git('rebase', '--abort')
                    return finished('error', '线上页推送失败：rebase 未完成，已中止并保留本地提交，下次再推')
                raise
            r = _git(*push, check=False, timeout=180)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return finished('error', f'线上页没更新成功：{exc}')
    if r.returncode:
        return finished('error', f'线上页推送失败，下次再推：{_last_line(r.stderr)}')
    return finished('ok', '线上页已推送' + (f'：{url()}' if url() else ''))
