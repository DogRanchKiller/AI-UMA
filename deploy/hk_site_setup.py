"""由本人在终端输入既有复盘密码，核对香港简报后保存网站发布材料。"""
import base64
import hmac
import json
import os
from pathlib import Path
import sys


def site_record(key, reader):
    iterations = int.from_bytes(reader[:4], 'big')
    if len(reader) != 52 or len(key) != 32 or iterations != 600_000:
        raise ValueError('香港简报的加密版本不符')
    salt = reader[4:20]
    if not hmac.compare_digest(reader[20:], hmac.digest(key, b'ashare-preopen-v1', 'sha256')):
        raise ValueError('密码与香港现有简报不匹配，未写入')
    return {'salt': base64.b64encode(salt).decode('ascii'), 'iter': iterations,
            'key': base64.b64encode(key).decode('ascii')}


if __name__ == '__main__':
    os.umask(0o077)
    target = Path(__file__).resolve().parent/'state/data/site_key.json'
    reader = Path.home()/'ashare-preopen/reader.bin'
    try:
        result = site_record(sys.stdin.buffer.read(33), reader.read_bytes())
        with target.open('x', encoding='ascii') as f:
            json.dump(result, f)
    except FileExistsError:
        raise SystemExit('已经设置过，保留现有配置')
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    print('密码匹配。香港已保存发布所需的派生材料，尚未切换发布端。')
