"""python -m deploy.hk_pages [--day YYYY-MM-DD]：核对公开站点并保存独立监测结果。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import hashlib
from http.client import HTTPException, HTTPSConnection
import json
from pathlib import Path
import re
from time import monotonic
from urllib.parse import quote

from ashare import online, paths
from ashare.daily import _write_text


HOST = 'dogranchkiller.github.io'
PREFIX = '/ashare-live/'
BASE_FILES = {'index.html', 'brief-worker.js', 'data.json', 'pages.json', 'pages-index.json'}
EMPTY_HASH = hashlib.sha256(b'').hexdigest()
BATCH_SECONDS = 300


def public_files(proof):
    channels = set(proof['pages'])
    if not isinstance(proof['pages'], dict) or channels not in (
        set(online.CHANNELS), set(online.CHANNELS + online.RESEARCH_CHANNELS)
    ):
        raise ValueError('栏目不完整')
    files = proof['files']
    if not isinstance(files, dict) or files.get('.nojekyll') != EMPTY_HASH:
        raise ValueError('发布标记不符')
    expected = BASE_FILES | {f'page-{name}.json' for name in channels}
    if any(name.startswith(('page-detail-', 'page-market-')) or name == 'page-directory.json'
           for name in files):
        expected.update(f'page-detail-{i}.json' for i in range(online.DETAIL_GROUPS))
    markets = sum(name.startswith('page-market-') for name in files)
    if markets or 'page-directory.json' in files:
        expected.add('page-directory.json')
        expected.update(f'page-market-{i}.json' for i in range(markets))
    if files.keys() != expected | {'.nojekyll'}:
        raise ValueError('回执文件清单不符')
    if any(not re.fullmatch(r'[0-9a-f]{64}', files[name]) or files[name] == EMPTY_HASH
           for name in expected):
        raise ValueError('文件摘要无效')
    return {name: files[name] for name in sorted(expected)}


def _read_file(item, deadline):
    name, expected = item
    result = dict(ok=False, http=None, bytes=0, expected_sha256=expected)
    if monotonic() >= deadline:
        result['error'] = 'batch_timeout'
        return name, result
    conn = HTTPSConnection(HOST, timeout=20)
    try:
        # 固定主机和路径。http.client 不跟随重定向，也不加载登录凭据。
        conn.request('GET', PREFIX + quote(name, safe=''), headers={'Accept-Encoding': 'identity'})
        with conn.getresponse() as response:
            result['http'] = response.status
            if response.status != 200:
                result['error'] = 'not_published' if response.status == 404 else 'http_status'
            else:
                digest = hashlib.sha256()
                while chunk := response.read1(256 * 1024):
                    result['bytes'] += len(chunk)
                    digest.update(chunk)
                    if monotonic() >= deadline:
                        raise TimeoutError
                result['sha256'] = digest.hexdigest()
                if response.length not in (None, 0):
                    # read(size) 遇到提前 EOF 会直接返回空串，length 留着未收到的字节数。
                    result['error'] = 'incomplete_body'
                elif result['sha256'] != expected:
                    result['error'] = 'digest_mismatch'
                else:
                    result['ok'] = True
    except TimeoutError:
        result['error'] = 'timeout'
    except (OSError, HTTPException):
        result['error'] = 'network_error'
    finally:
        conn.close()
    return name, result


def verify(data: Path, day=None):
    receipt = data / 'online_receipt.json'
    pending = data / 'online_repack.pending'
    result = dict(ok=False, site=f'https://{HOST}{PREFIX}', files={})
    try:
        if pending.exists():
            raise ValueError('有待重打包批次')
        raw = receipt.read_bytes()
        proof = json.loads(raw)
        if not re.fullmatch(r'[0-9a-f]{40}', proof['commit']):
            raise ValueError('提交号无效')
        receipt_day = date.fromisoformat(proof['day']).isoformat()
        result.update(commit=proof['commit'], day=receipt_day)
        if day is not None and day != receipt_day:
            raise ValueError('回执日期不符')
        files = public_files(proof)
        deadline = monotonic() + BATCH_SECONDS
        with ThreadPoolExecutor(max_workers=4) as pool:
            result['files'] = dict(pool.map(lambda item: _read_file(item, deadline), files.items()))
        if pending.exists() or receipt.read_bytes() != raw:
            raise ValueError('回读期间发布批次变化')
        result['ok'] = all(row['ok'] for row in result['files'].values())
    except (OSError, KeyError, ValueError, TypeError) as exc:
        result['error'] = str(exc) if type(exc) is ValueError else '回执缺失或格式错误'
    result['checked_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, default=paths.DATA)
    parser.add_argument('--day', help='要求发布回执属于此交易日')
    args = parser.parse_args(argv)
    output = args.data / 'pages_readback.json'
    started = datetime.now(timezone.utc).isoformat(timespec='seconds')
    _write_text(json.dumps(dict(ok=False, status='checking', started_at=started, files={})), output)
    result = verify(args.data, args.day)
    result.update(status='finished', started_at=started)
    _write_text(json.dumps(result, ensure_ascii=False, indent=2), output)
    passed = sum(row['ok'] for row in result['files'].values())
    print(f"{passed}/{len(result['files'])} {output}")
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
