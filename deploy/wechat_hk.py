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
    if not all(isinstance(value,str) and value.strip() for value in
               (config['appid'],config['template'],config['recipientHash'],account['secret'])):
        raise SystemExit('incomplete_account')
    with requests.Session() as client:
        client.trust_env = False
        auth = client.post(API + 'stable_token', json={
            'grant_type': 'client_credential', 'appid': config['appid'],
            'secret': account['secret'], 'force_refresh': False,
        }, timeout=(5, 12), allow_redirects=False)
        auth.raise_for_status()
        token = auth.json()
        if auth.status_code!=200 or not isinstance(token.get('access_token'),str) or not token['access_token']:
            code = token.get('errcode')
            raise SystemExit('auth_' + (str(code) if type(code) is int else 'unknown'))
        result = client.get(API + 'user/get', params={'access_token': token['access_token']},
                            timeout=(5, 12), allow_redirects=False)
        result.raise_for_status()
        fans = result.json()
        code = fans.get('errcode',0)
        if result.status_code!=200 or type(code) is not int or code:
            raise SystemExit('fans_' + (str(code) if type(code) is int else 'unknown'))
        users = fans.get('data', {}).get('openid', [])
        if (type(fans.get('total')) is not int or fans['total'] != 1 or not isinstance(users,list)
                or len(users) != 1 or not isinstance(users[0],str) or not users[0].strip() or
                hashlib.sha256(users[0].encode()).hexdigest() != config['recipientHash']):
            raise SystemExit('recipient_mismatch')
        return token['access_token'], users[0], config['template']


def readiness():
    """只核文件类型、权限和开关，不解密、不访问微信。"""
    home = Path.home()
    root = home/'ashare-accept-1215/full-1218'
    state = root/'state'
    relay = home/'.config/ai-uma'
    checks = {}
    for key,path in [('base',BASE),('key_dir',KEY.parent),('key',KEY),('box',BOX),('target',TARGET)]:
        try:
            require_private(path)
            checks[key] = path.is_dir() if key in ('base','key_dir') else path.is_file() and path.stat().st_size>0
        except (OSError,SystemExit):
            checks[key] = False
    checks['self_test_recorded'] = (BASE/'self-test-once.json').exists()
    checks['legacy_confirmed'] = (BASE/'trial-1217/confirmed').exists()
    checks['handover'] = (root/'handover.json').is_file()
    for flag in ('formal','private_jobs','notify','relay','publish'):
        checks[flag] = (state/f'{flag}_enabled').is_file()
    checks['reader'] = (home/'ashare-preopen/reader.bin').is_file()
    checks['relay_profile'] = (relay/'relay.json').is_file()
    checks['relay_key_candidate'] = any(path.is_file() for path in relay.glob('*.key'))
    return checks


def main(action):
    os.umask(0o077)
    if action == 'readiness':
        print(json.dumps(readiness(),sort_keys=True))
        return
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
