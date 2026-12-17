"""香港微信测试号托管。只返回脱敏状态，无消息发送操作。"""
import hashlib
import json
import os
from pathlib import Path
import sys

from cryptography.fernet import Fernet, InvalidToken
import requests


BASE = Path.home() / '.ashare-wechat'
KEY = Path.home() / '.config/ashare-wechat/storage.key'
BOX = BASE / 'account.enc'
TARGET = BASE / 'target.sha256'
API = 'https://api.weixin.qq.com/cgi-bin/'


def require_private(path):
    info = path.lstat()
    if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise SystemExit('unsafe_permissions')


def unlock():
    for path in (BASE, KEY.parent, KEY, BOX):
        require_private(path)
    return json.loads(Fernet(KEY.read_bytes()).decrypt(BOX.read_bytes()))


def authorize(account):
    target = account['target']
    require_private(TARGET)
    if hashlib.sha256(target.encode()).hexdigest() != TARGET.read_text('ascii').strip():
        raise SystemExit('wrong_target')
    config = json.loads(target)
    with requests.Session() as client:
        client.trust_env = False
        auth = client.post(API + 'stable_token', json={
            'grant_type': 'client_credential', 'appid': config['appid'],
            'secret': account['secret'], 'force_refresh': False,
        }, timeout=(5, 12), allow_redirects=False)
        auth.raise_for_status()
        token = auth.json()
        if not token.get('access_token'):
            code = token.get('errcode')
            raise SystemExit('auth_' + (str(code) if type(code) is int else 'unknown'))
        result = client.get(API + 'user/get', params={'access_token': token['access_token']},
                            timeout=(5, 12), allow_redirects=False)
        result.raise_for_status()
        fans = result.json()
        if type(fans.get('errcode')) is int and fans['errcode']:
            raise SystemExit('fans_' + str(fans['errcode']))
        users = fans.get('data', {}).get('openid', [])
        if (fans.get('total') != 1 or len(users) != 1 or
                hashlib.sha256(users[0].encode()).hexdigest() != config['recipientHash']):
            raise SystemExit('recipient_mismatch')
        return token['access_token'], users[0], config['template']


def main(action):
    os.umask(0o077)
    require_private(BASE)
    if action == 'check':
        authorize(unlock())
        print('verified_one')
    elif action == 'install':
        if BOX.exists():
            raise SystemExit('already_installed')
        account = json.load(sys.stdin)
        authorize(account)
        KEY.parent.mkdir(mode=0o700, exist_ok=True)
        require_private(KEY.parent)
        if not KEY.exists():
            with KEY.open('xb') as f:
                f.write(Fernet.generate_key())
        require_private(KEY)
        cipher = Fernet(KEY.read_bytes()).encrypt(json.dumps(account).encode())
        with BOX.open('xb') as f:
            f.write(cipher)
        if unlock() != account:
            raise SystemExit('readback_failed')
        print('stored_one')
    else:
        raise SystemExit('unknown_action')


if __name__ == '__main__':
    try:
        main(sys.argv[1])
    except (OSError, ValueError, InvalidToken, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise SystemExit('failed_' + type(exc).__name__) from None
