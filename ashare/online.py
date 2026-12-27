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
import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import subprocess
from contextlib import contextmanager
from datetime import datetime
from time import monotonic

from . import assets, live, paths, run_status, web

REPO = 'https://github.com/DogRanchKiller/ashare-live.git'   # 可用环境变量 ASHARE_SITE_REPO 换一个
ITER = 600_000
MIN_LEN = 8
CHANNELS = ('复盘', '每日精选', '历史', '体检', '规则', '模拟', '因子', '发现', '个股分析') + web.HUBS
RESEARCH_CHANNELS = ('决策', 'AI研究', '事后复盘')
DETAIL_GROUPS = 32
DETAIL_START = '<script type="application/json" id="detail-changes" data-split>'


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


def _git(*args, check: bool = True, timeout: float = 60, cwd=None) -> subprocess.CompletedProcess:
    # 计划任务里没人能点登录窗口：不弹窗、不等输入，凭据用 Git 凭据管理器里存着的
    env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GCM_INTERACTIVE': 'never', 'LC_ALL': 'C',
           'GIT_HTTP_LOW_SPEED_LIMIT': '1000', 'GIT_HTTP_LOW_SPEED_TIME': '30'}
    proc = subprocess.Popen(['git', *args], cwd=cwd or paths.SITE, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace')
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        # Git for Windows 的孙进程也持有输出管道，要在结束外壳之前收掉整棵树。
        try:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)], timeout=3,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        finally:
            proc.kill()
            proc.wait()
        raise
    r = subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)
    if check and r.returncode:
        raise subprocess.SubprocessError(f'git {args[0]}：{_last_line(r.stderr or r.stdout)}')
    return r


def _check_remote(git, expected):
    if git('remote', 'get-url', '--push', '--all', 'origin').stdout.splitlines() != [expected]:
        raise ValueError('仓库的推送地址不符')


def _check_index(git, files):
    staged = git('diff', '--cached', '--no-renames', '--name-only', '-z').stdout.split('\0')
    if set(filter(None, staged)).difference(files):
        raise ValueError('暂存区含本次白名单以外的文件，已保留暂存区')


def _push(git=None, repo=None, github=None, *, receipt=False):
    git = git or _git
    repo = repo or paths.SITE
    behind = ('\t[rejected] (fetch first)', '\t[rejected] (non-fast-forward)')
    rebased = False
    options = [()]
    deadline = monotonic() + 180

    def remaining():
        seconds = deadline - monotonic()
        if seconds <= 0:
            raise subprocess.TimeoutExpired('git push', 180)
        return min(60, seconds)

    def push(config):
        commit = git('rev-parse', 'refs/heads/main').stdout.strip() if receipt else None
        ref = f'{commit}:refs/heads/main' if receipt else 'main'
        return git(*config, 'push', '--porcelain', '-q', 'origin', ref, check=False, timeout=remaining()), commit

    for config in options:
        try:
            r, commit = push(config)
            if not rebased and any(line.startswith('!\t') and line.endswith(behind) for line in r.stdout.splitlines()):
                git(*config, 'fetch', 'origin', 'main', timeout=remaining())
                try:
                    git('rebase', 'origin/main', timeout=remaining())
                except subprocess.SubprocessError:
                    if any((repo / '.git' / d).exists() for d in ('rebase-merge', 'rebase-apply')):
                        git('rebase', '--abort')
                        raise subprocess.SubprocessError('rebase 未完成，已中止并保留本地提交')
                    raise
                rebased = True
                r, commit = push(config)
            if not r.returncode:
                return commit
            msg = _last_line(r.stderr or r.stdout)
            if not any(word in r.stderr.lower() for word in ('failed to connect', 'could not resolve host',
                       'timed out', 'operation too slow', 'connection reset', 'connection was reset', 'connection refused',
                       'network is unreachable', 'schannel', 'ssl', 'tls', 'http2', 'early eof', 'remote end hung up')):
                break
        except subprocess.TimeoutExpired:
            msg = '连接超时'
        if monotonic() >= deadline:
            break
        if not config and (url() if github is None else github):
            try:
                ips = [a[4][0] for a in socket.getaddrinfo('github.com', 443, type=socket.SOCK_STREAM)]
            except OSError:
                ips = []
            for ip in list(dict.fromkeys([*ips, '20.205.243.166', '140.82.113.3']))[:4]:
                address = f'[{ip}]' if ':' in ip else ip
                options.append(('-c', f'http.curloptResolve=github.com:443:{address}', '-c', 'http.version=HTTP/1.1'))
    raise subprocess.SubprocessError(f'推送失败，下次再推：{msg}')


def _finished(log, result, msg):
    log(msg)
    try:
        run_status.record('online', result, msg)
    except Exception as exc:
        log(f'记录线上状态失败：{exc}')
    return result == 'ok'


def retry_pending(log):
    if not paths.PUSH_ENABLED or not paths.SITE_KEY.is_file():
        return
    try:
        if (paths.DATA/'online_repack.pending').exists():
            from .daily import refresh_live
            return refresh_live()
        if not (paths.SITE / '.git').exists():
            return
        if _git('rev-parse', '--verify', '--quiet', 'refs/heads/main', check=False).returncode:
            return
        # 首次推送失败时没有跟踪分支，main 上已有的提交也要补推。
        ref = 'refs/remotes/origin/main'
        tracked = _git('rev-parse', '--verify', '--quiet', ref, check=False).returncode == 0
        if tracked and not _git('rev-list', '-1', ref+'..refs/heads/main').stdout.strip():
            return
        _check_remote(_git, _remote())
        _push()
        _finished(log, 'ok', '线上页积压提交已补推')
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        _finished(log, 'error', f'线上页补推失败：{exc}')


def _discover_parts(html):
    """首屏只留关注表的日线摘要字段，完整变化和 K 线按同一代码分组。"""
    head, _, tail = html.partition(DETAIL_START)
    raw, sep, tail = tail.partition('</script><script type="application/json" id="detail-candles">')
    candles, end, tail = tail.partition('</script>')
    if not sep or not end:
        raise ValueError('发现页详情段不完整')
    groups = [dict(changes={}, candles={}, stocks={}) for _ in range(DETAIL_GROUPS)]
    summaries = {}
    for day, rows in json.loads(raw).items():
        summaries[day] = {code: values[10:] for code, values in rows.items()}
        for code, values in rows.items():
            groups[int(code[2:]) % DETAIL_GROUPS]['changes'].setdefault(day, {})[code] = values
    for code, bars in json.loads(candles).items():
        groups[int(code[2:]) % DETAIL_GROUPS]['candles'][code] = bars
    return head, tail, summaries, groups


def _stock_parts(html, groups):
    """两页实际使用相同的 K 线才共享；搜索、同行及自选对比仍由设备本地完成。"""
    if 'id="stock-search" data-split' not in html:
        return None
    head, marker, tail = html.partition('<script type="application/json" id="stock-data">')
    raw, end, tail = tail.partition('</script>')
    data = json.loads(raw)
    bars = data.pop('candles')
    if any(groups[int(c[2:]) % DETAIL_GROUPS]['candles'].get(c) != v for c, v in bars.items()):
        return None
    keep = {'name', 'industry', 'theme', 'lists', 'pct', 'week', 'month', 'r5', 'r20', 'r60',
            'vx', 'nets', 'high20', 'close', 'earnings'}
    for code, row in data['stocks'].items():
        group = groups[int(code[2:]) % DETAIL_GROUPS]
        group['stocks'][code] = {k: row.pop(k) for k in list(row) if k not in keep}
    return head + marker, data, end + tail


def _market_data(content):
    raw = content.partition('id="discover-data">')[2].partition('</script>')[0]
    return json.loads(raw) if raw else {}


def _market_days(data):
    return sorted(day for day, quote in data.get('market', {}).items() if quote.get('rows'))


def _split_market(data, groups, add, tags):
    """研究日按需还原。首日筛选依赖前几天的涨跌标记、资金和四榜记录。"""
    from . import web_discover

    days = _market_days(data)
    market = data['market']
    current = market[days[-1]]['rows']
    compact = lambda obj: json.dumps(obj, ensure_ascii=False, separators=(',', ':'))
    add('directory', compact({'day': days[-1], 'rows': {c: r[:4] for c, r in current.items()}}))
    for i, day in enumerate(days[:-1]):
        m = market[day]
        rows = m.pop('rows')
        name = f'market-{i}'
        add(name, compact({'day': day, 'rows': rows}))
        m['archive'] = [name, tags[name]]
        m['trail'] = {c: r[5:7] for c, r in rows.items()}
        # 个股的逐日趋势需要同一代码的历史行，不必下载过往每一天的全市场。
        for code, row in rows.items():
            group = groups[int(code[2:]) % DETAIL_GROUPS]
            group.setdefault('past', {}).setdefault(day, {})[code] = row
    # 旧存档也使用本次与分包协议配套的脚本。本地存档仍然自包含。
    html = web_discover.page({**data, 'changes': {}, 'candles': {}})
    return html.partition(DETAIL_START)[0], html.partition('id="detail-candles">')[2].partition('</script>')[2]


def site_files(data: dict, pages: dict | None, key: bytes, salt: str, iterations: int) -> dict:
    def box(obj, compress=False):
        plain = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        header = {'v': 1, 'salt': salt, 'iter': iterations}
        if compress or len(plain) > 4096:
            plain = gzip.compress(plain, mtime=0)
            header['z'] = 'gzip'
        return {**header, **seal(key, plain)}

    index = live.page(online=True)
    # data.json 里带上页面的版本号：开着的旧页面比对后自己重新载入换新（live-boot.js 的 upgrade）
    shell = live.shell(index)
    files = {'index.html': index, '.nojekyll': ''}
    entry = {**data, 'shell': shell} if shell else data
    boxes = {'data.json': box(entry)}
    if pages:
        files['brief-worker.js'] = assets.text('brief-worker.js').replace('__SHELL__', shell)
        # 分栏不带全站版号，只有内容或密钥变化才换校验码。
        tags = {}
        def add(name, content):
            part = box({'pages': {name: content}}, compress=True)
            boxes[f'page-{name}.json'] = part
            tags[name] = part['tag']

        channels = dict(pages)
        routes = dict(web.PAGES)
        available = {routes.get(k, k+'.html') for k in channels} | {'盘中.html'}
        if data.get('recoveredDay') and '事后复盘' in channels:
            available.add(data['recoveredDay']+'-事后复盘.html')
        for name in CHANNELS + RESEARCH_CHANNELS:
            if name not in channels:
                continue
            content = channels[name]
            if name in web.HUBS:
                content = web.shared_hub(content, available)
            if name == '发现' and DETAIL_START in content:
                head, tail, summaries, groups = _discover_parts(content)
                market = _market_data(head)
                if _market_days(market):
                    head, tail = _split_market(market, groups, add, tags)
                stock = _stock_parts(channels.get('个股分析', ''), groups)
                checks = []
                for i, group in enumerate(groups):
                    label = f'detail-{i}'
                    add(label, json.dumps(group, ensure_ascii=False, separators=(',', ':')))
                    checks.append(tags[label])
                manifest = json.dumps(dict(tags=checks, summaries=summaries), ensure_ascii=False, separators=(',', ':'))
                content = (head + '<script type="application/json" id="detail-index">'
                           + manifest.replace('<', '\\u003c') + '</script>' + tail)
                if stock:
                    start, report, end = stock
                    if '决策' not in channels:
                        report.pop('prices', None)
                    report['detailTags'] = checks
                    raw = json.dumps(report, ensure_ascii=False, separators=(',', ':'))
                    channels['个股分析'] = start + raw.replace('<', '\\u003c') + end
            add(name, content)
        # 首页和栏目校验码一次取齐。完整简报仍留在 data.json，旧外壳也能直接打开。
        home = entry.copy()
        if entry.get('brief'):
            home['brief'] = {k: entry['brief'].get(k) for k in ('up', 'down', 'target')}
            home['briefTag'] = boxes['data.json']['tag']
        boxes['pages-index.json'] = box({'v': data['pages_v'], 'tags': tags, 'home': home})
    return {**files, **{name: json.dumps(b) + '\n' for name, b in boxes.items()}}


def _digest(text):
    return hashlib.sha256(text.encode('utf8')).hexdigest()


def _inputs(data, pages):
    from . import web_history
    raw = pages.get('个股分析','').partition('id="stock-data">')[2].partition('</script>')[0]
    stock = json.loads(raw) if raw else {}
    live_data = {k:v for k,v in data.items() if k != 'pages_v'}
    return dict(day=data.get('day'), pages_v=data.get('pages_v'), stock_day=stock.get('day'),
                updated=stock.get('updated'), disclosure=stock.get('disclosureVersion'),
                pages={k:_digest(v) for k,v in pages.items()},
                history=_digest(web_history.stable_shared(pages.get('历史',''))),
                live=_digest(json.dumps(live_data,ensure_ascii=False,sort_keys=True,separators=(',',':'))))


def _verify_files(commit, hashes, *, repo=None):
    # 直接读取最终提交的原始字节；Windows 变基后工作树可能已转成 CRLF。
    objects = ''.join(f'{commit}:{name}\n' for name in hashes).encode('utf8')
    raw = subprocess.run(['git','cat-file','--batch'],cwd=repo or paths.SITE,input=objects,
                         capture_output=True,timeout=60,check=True).stdout
    pos = 0
    for name, digest in hashes.items():
        end = raw.index(b'\n',pos)
        _, kind, size = raw[pos:end].split()
        pos = end + 1 + int(size)
        if kind != b'blob' or hashlib.sha256(memoryview(raw)[end+1:pos]).hexdigest() != digest:
            raise ValueError(f'提交与本次打包不符：{name}')
        pos += 1


def _retired(files):
    """只处理当前分支托管的栏目与分片，保留盘前简报等独立产物。"""
    managed = {f'page-{k}.json' for k in CHANNELS+RESEARCH_CHANNELS} | {'page-directory.json', 'pages.json'}
    tracked = _git('ls-tree','-z','--name-only','HEAD',check=False).stdout.split('\0')
    return [n for n in tracked if n not in files and
            (n in managed or re.fullmatch(r'page-(?:detail|market)-[0-9]+\.json',n))]


def check_receipt(day, feed):
    from . import daily, decision_feed, web_stock
    if (paths.DATA/'online_repack.pending').exists():
        return False, '仍有待重打包批次'
    try:
        proof = json.loads((paths.DATA/'online_receipt.json').read_bytes())
        data, pages = daily._live_payload()
        channels = CHANNELS + (RESEARCH_CHANNELS if data.get('recoveredDay') else ())
        if paths.core_only():
            channels = tuple(k for k in CHANNELS + RESEARCH_CHANNELS
                             if k in pages or k not in ('因子','发现','AI研究','事后复盘','决策'))
        if set(pages) != set(channels):
            return False, '公开栏目不齐'
        current = _inputs(data,pages)
        stamp = decision_feed.batch_time(feed.get('updated'))
        if (not stamp or str(stamp.date()) != day or current['day'] != day or current['stock_day'] != day
                or current['updated'] != stamp.strftime('%H:%M') or current['disclosure'] != web_stock.disclosure_version(feed)):
            return False, '个股分析未包含当日最终补数'
        if any(proof.get(k) != current[k] for k in ('day','stock_day','updated','disclosure','live','history')):
            return False, '盘中数据、补数或历史内容已变化'
        if any(proof['pages'].get(k) != current['pages'][k] for k in channels if k != '历史'):
            return False, '共享栏目已变化，需重打包'
        if proof['pages'] == current['pages'] and proof['pages_v'] != data['pages_v']:
            return False, '栏目版本不符'
        files = {'.nojekyll','index.html','brief-worker.js','data.json','pages-index.json',*(f'page-{k}.json' for k in channels)}
        if DETAIL_START in pages.get('发现', ''):
            files.update(f'page-detail-{i}.json' for i in range(DETAIL_GROUPS))
            days = _market_days(_market_data(pages['发现']))
            if days:
                files.add('page-directory.json')
                files.update(f'page-market-{i}.json' for i in range(len(days)-1))
        if set(proof['files']) != files or not proof['pages_v'] or set(proof['pages']) != set(channels):
            return False, '回执不完整'
        _check_remote(_git,_remote())
        if _retired(files):
            return False, '站点存在已退出的栏目或分片'
        commit = proof['commit']
        local, tracked = _git('rev-parse','refs/heads/main','refs/remotes/origin/main').stdout.splitlines()
        if local != tracked or not re.fullmatch('[0-9a-f]{40}',commit):
            return False, '本地或跟踪分支与推送回执不符'
        if local != commit:
            if _git('merge-base','--is-ancestor',commit,local,check=False).returncode:
                return False, '推送回执不在当前分支历史中'
            changes = _git('diff','--no-renames','--name-status',commit,local).stdout.splitlines()
            if not changes or not all(re.fullmatch(r'A\t(?:preopen|b[0-9]{8})\.html',line) for line in changes):
                return False, '推送回执之后有非盘前简报变更'
            _verify_files(commit,proof['files'])
        _verify_files(local,proof['files'])
        return True, f"Git 已接收 {commit[:12]}，补数 {current['updated']}，{len(pages)} 栏；未核 Pages 加载"
    except (OSError, ValueError, KeyError, TypeError, AttributeError, daily.Skip, subprocess.SubprocessError):
        return False, '缺可核对的推送回执或批次文件'


@contextmanager
def _site_writer():
    # 业务锁忙不等于站点在发布。只与正在打包或更新回执的发布者互斥，不等待业务锁。
    if not paths.core_only():
        yield
        return
    with (paths.HOME/'site-publish.lock').open('a+b') as lock:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _delivered(local, *, resuming):
    tracked = 'refs/remotes/origin/main'
    remote = _git('rev-parse', '--verify', '--quiet', tracked, check=False).stdout.strip()
    if resuming and local != remote:
        # 上次可能在远端接收后、更新跟踪分支前中断。先核实，再决定是否补推原提交。
        _git('fetch', '-q', 'origin')
        remote = _git('rev-parse', '--verify', '--quiet', tracked, check=False).stdout.strip()
    return local == remote


def retry_committed(day, log):
    """业务不可读时仅核对已提交的密文，不读工作树或暂存区，也不变基。"""
    from .daily import _write_text
    if not paths.PUSH_ENABLED or not paths.SITE_KEY.is_file():
        return False
    pending = paths.DATA/'online_repack.pending'
    try:
        with _site_writer():
            stamp = pending.stat()
            proof = json.loads(pending.read_bytes())
            if proof['day'] != day or not proof['pages_v'] or not proof['pages']:
                raise ValueError('待推批次非当日完整页面')
            if not paths.enabled('research_pages') and set(RESEARCH_CHANNELS).intersection(proof['pages']):
                raise ValueError('待推批次包含已关闭的研究栏目')
            files = proof['files']
            required = {'.nojekyll','index.html','brief-worker.js','data.json','pages-index.json',
                        *(f'page-{name}.json' for name in proof['pages'])}
            if not required.issubset(files):
                raise ValueError('待推批次文件不齐')
            _check_remote(_git, _remote())
            commit = _git('rev-parse', 'refs/heads/main').stdout.strip()
            if proof.get('commit', commit) != commit:
                raise ValueError('待推版本与本地提交不符')
            _verify_files(commit, files)
            if not _delivered(commit, resuming=True):
                # 通用 _push 遇到分叉会变基，恢复档只允许推核对过的对象。
                _git('push', '--porcelain', '-q', 'origin', f'{commit}:refs/heads/main')
            latest = pending.stat()
            if not os.path.samestat(latest, stamp) or latest.st_mtime_ns != stamp.st_mtime_ns:
                raise ValueError('补推期间待推批次已更新')
            proof.update(commit=commit, at=datetime.now().isoformat(timespec='seconds'))
            _write_text(json.dumps(proof,ensure_ascii=False), paths.DATA/'online_receipt.json')
            pending.unlink()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        return _finished(log, 'error', f'线上页已提交批次补推失败：{exc}')
    return _finished(log, 'ok', '线上页已提交批次已核对送达')


def publish(data: dict, log, pages: dict | None = None, *, only_changed=False) -> bool:
    """加密写进仓库副本，提交并推送。没设密码就不发；出错只记日志，不抛出。返回是否推送成功。

    pages：栏目名 → 整页 HTML，同一把钥匙加密分栏和索引。
    """
    if not paths.PUSH_ENABLED:
        return _finished(log, 'skip', '独立目录试跑，仅生成本地页面')
    if not paths.SITE_KEY.exists():
        return _finished(log, 'skip', '线上页没设密码，没有更新（设密码：python -m ashare password）')
    try:
        with _site_writer():
            return _publish(data, log, pages, only_changed)
    except OSError as exc:
        return _finished(log, 'error', f'线上页发布锁未取得：{exc}')


def _publish(data, log, pages, only_changed):
    try:
        pending = paths.DATA/'online_repack.pending'
        resuming = only_changed and pending.is_file()
        pending.touch()
        k = json.loads(paths.SITE_KEY.read_text(encoding='utf-8'))
        key = base64.b64decode(k['key'])

        files = site_files(data, pages, key, k['salt'], k['iter'])
        if not (paths.SITE / '.git').exists():
            paths.SITE.mkdir(parents=True, exist_ok=True)
            _git('init', '-q', '-b', 'main')
            _git('remote', 'add', 'origin', _remote())
        _check_remote(_git, _remote())
        for name, body in files.items():
            (paths.SITE / name).write_text(body, encoding='utf-8', newline='\n')
        retired = _retired(files)
        _check_index(_git, set(files).union(retired))
        if retired:
            _git('rm','--ignore-unmatch','--',*retired)
        _git('add', '--', *files)
        _check_index(_git, set(files).union(retired))
        changed = _git('diff', '--cached', '--quiet', check=False).returncode
        if changed:
            _git('commit', '-q', '-m', f'更新 {datetime.now():%m-%d %H:%M}')
        from .daily import _write_text
        proof = _inputs(data,pages or {})
        proof['files'] = {name:_digest(body) for name,body in files.items()}
        if only_changed:
            proof['commit'] = _git('rev-parse', 'refs/heads/main').stdout.strip()
        _write_text(json.dumps(proof,ensure_ascii=False),pending)
        commit = None
        if only_changed and not changed and _delivered(proof['commit'], resuming=resuming):
            commit = proof['commit']
        reused = commit is not None
        if not reused:
            commit = _push(receipt=True)
        _verify_files(commit,proof['files'])
        receipt = paths.DATA/'online_receipt.json'
        proof['commit'] = commit
        if reused and receipt.is_file():
            from .automation import _read
            previous = _read(receipt)
            if all(previous.get(k) == v for k,v in proof.items()):
                pending.unlink(missing_ok=True)
                return True
        proof['at'] = datetime.now().isoformat(timespec='seconds')
        _write_text(json.dumps(proof,ensure_ascii=False),receipt)
        pending.unlink(missing_ok=True)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return _finished(log, 'error', f'线上页没更新成功：{exc}')
    if reused:
        return _finished(log, 'ok', '线上页内容未变，已核对提交，无需推送')
    return _finished(log, 'ok', '线上页已推送' + (f'：{url()}' if url() else ''))
