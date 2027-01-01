"""单用户 HTTPS 入口的 WSGI 会话层。无监听、无磁盘状态。"""
from collections import deque
from contextlib import closing
from dataclasses import dataclass
from hashlib import pbkdf2_hmac, sha256
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from ipaddress import ip_address
import gzip
import json
from math import ceil
import re
import secrets
import sqlite3
from threading import Lock
from time import monotonic
from urllib.parse import parse_qsl, urlsplit

from .assets import text


_COOKIE = '__Host-wealth'
_DEVICE = '__Host-trial-device'
_DELIVERY = '/trial-delivery'
_TTL = 12 * 3600
_WINDOW = 300
_DESK = '/desk.html'
_RESOURCES = {'/desk.js', '/market-index.json'}
_GET = {_DESK, '/quotes.js', '/wealth-push.webmanifest', '/wealth-push-sw.js', '/wealth-push.js', '/favicon.ico'} | _RESOURCES
_POST = {'/office', '/book', '/wealth-push/subscription', '/exception'}
_HTML = 'text/html; charset=utf-8'
_PAGE = '''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,"><title>{title} · 财富助手</title><style>{css}
body{{padding:0}}main{{max-width:32rem;margin:6vh auto;padding:20px}}
#gate{{max-width:396px;margin:12vh auto 0;padding:30px}}h1{{font-size:1.6rem;margin:10px 0}}
p,small{{color:var(--text2)}}p{{margin:4px 0 24px}}small{{display:block;font-size:14px}}
input,button,a{{font:inherit;font-size:16px;min-height:44px;border-radius:var(--r2)}}
button,a{{display:inline-flex;align-items:center;justify-content:center;color:var(--accent);cursor:pointer}}
button{{padding:8px 12px;border:0;background:var(--fill2)}}button:hover{{background:var(--fill)}}
input,#gate button{{display:block;width:100%;margin:12px 0}}
input{{padding:8px 12px;color:var(--text);background:var(--fill2);border:1px solid var(--line2)}}
#gate button{{background:var(--pri);color:var(--on-pri)}}
section{{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:16px 0;border-top:1px solid var(--line2)}}
section button{{flex:none}}strong{{display:block;font-size:17px}}
</style><body><main>{content}</main></body></html>'''
_CHECK = '''<script>
let timer,turn=0;
const list=document.querySelector('main'),offline=document.createElement('main');
offline.hidden=true;
offline.innerHTML='<h1>暂时连不上</h1><p role="status"></p><button>重试</button>';
document.body.append(offline);
const hint=offline.querySelector('p'),retry=offline.querySelector('button');
retry.onclick=()=>{hint.textContent='正在重试…';check()};
// 切后台或离开后，在途核对作废；回到前台重新核对成功才显示设备。
function conceal(){turn++;clearTimeout(timer);list.hidden=true}
async function check(){
  if(document.hidden) return conceal();
  clearTimeout(timer);
  const current=++turn;
  try {
    const res=await fetch('/session',{cache:'no-store'});
    if(current!==turn) return;
    if(res.status===401) return location.replace('/desk.html');
    if(!res.ok) throw Error();
    const {remaining}=await res.json();
    if(current!==turn) return;
    list.hidden=false;offline.hidden=true;
    timer=setTimeout(check,Math.min(remaining,30)*1000);
  } catch {
    if(current!==turn) return;
    list.hidden=true;
    hint.textContent='设备列表已隐藏，请检查网络后重试。';
    if(offline.hidden){offline.hidden=false;retry.focus()}
    timer=setTimeout(check,30000);
  }
}
addEventListener('pagehide',conceal);
addEventListener('pageshow',check);
document.addEventListener('visibilitychange',check);
</script>'''


@dataclass(frozen=True)
class _Session:
    number: int
    device: str
    end: float


def _device(agent):
    for name in ('iPhone', 'iPad', 'Android', 'Windows', 'Macintosh', 'Linux'):
        if name in agent:
            return name
    return '浏览器'


def password_record(password):
    """设置时保存返回的盐和校验值，运行时仅注入这两个 bytes。"""
    if len(password) < 12 or len(password.encode()) > 1024 or '\n' in password or '\r' in password:
        raise ValueError('独立密码至少 12 位，最多 1024 字节，不含换行')
    salt = secrets.token_bytes(16)
    return salt, _derive(password, salt)


def _derive(password, salt):
    return pbkdf2_hmac('sha256', password.encode(), salt, 600_000)


def _reply(start, code, body=b'', mime=_HTML, *, device_cookie=None, cache='no-store', **headers):
    start(f'{code} {HTTPStatus(code).phrase}', [
        ('Content-Type', mime), ('Content-Length', str(len(body))),
        ('Cache-Control', cache), ('Referrer-Policy', 'same-origin'),
        ('X-Content-Type-Options', 'nosniff'),
        ('Content-Security-Policy', "default-src 'self'; img-src 'self' data:; "
                                    "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                                    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"),
        *([('Set-Cookie', device_cookie)] if device_cookie else []),
        *((key.replace('_', '-'), value) for key, value in headers.items()),
    ])
    return [body]


def _cookie(token, seconds):
    return f'{_COOKIE}={token}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={seconds}'


def _form(env, name):
    if env.get('CONTENT_TYPE', '').split(';')[0] != 'application/x-www-form-urlencoded':
        return 415, ''
    try:
        size = int(env.get('CONTENT_LENGTH', ''))
        if not 0 < size <= 4096:
            return 400, ''
        raw = env['wsgi.input'].read(size)
        [(key, value)] = parse_qsl(raw.decode('ascii'), strict_parsing=True,
                                   errors='strict', max_num_fields=1)
        if key != name or len(raw) != size:
            return 400, ''
    except (ValueError, TypeError):
        return 400, ''
    return 0, value


class SafariGate:
    """包住私有 WSGI 应用。由可信入口提供实际 HTTPS 协议和原始 Host。"""

    def __init__(self, app, address, record, *, clock=monotonic, trial=None):
        # 允许本机 HTTPS 验收使用独立端口。未加方括号的 IPv6 按纯地址处理。
        target = urlsplit('//' + (f'[{address}]' if address.count(':') > 1 and not address.startswith('[') else address))
        ip = ip_address(target.hostname)
        self.host = str(ip) if ip.version == 4 else f'[{ip}]'
        if target.port and target.port != 443:
            self.host += f':{target.port}'
        self.app = app
        self.salt, self.digest = record
        self.clock = clock
        self.lock = Lock()
        self.failures = deque()
        self.sessions = {}
        self.number = 0
        self.trial = trial
        if trial:
            self.registry = trial.office.path.parent/'trial-devices.db'
            with closing(sqlite3.connect(self.registry)) as db, db:
                db.execute('CREATE TABLE IF NOT EXISTS devices (number INTEGER PRIMARY KEY AUTOINCREMENT, '
                           'digest BLOB UNIQUE NOT NULL)')
        self.css = text('site.css') + text('site-light.css')

    def _login_page(self, start, messages, code=200, message='本次登录最长有效 12 小时。', **headers):
        action = 'login-messages' if messages else 'login'
        button = '登录并查看消息' if messages else '登录'
        form = f'''<form id="gate" method="post" action="/desk.html?{action}"><h1>财富助手</h1>
        <p role="status">{message}</p><label for="password">独立登录密码</label>
        <input id="password" name="password" type="password" autocomplete="current-password" required>
        <button>{button}</button></form>'''
        return _reply(start, code, _PAGE.format(title='登录', css=self.css, content=form).encode(), **headers)

    def _devices(self, start, current, now):
        rows = ['<a href="/desk.html">返回首页</a><h1>登录设备</h1>',
                '<p>每次登录最长有效 12 小时。撤销后，该设备需要重新登录。</p>']
        active = set(self.trial.delivery.devices()) if self.trial else set()
        if self.trial:
            rows.append('<p>关闭网页后演练继续。退出或撤销会停止对应设备的模拟推送。<br><a href="/desk.html?messages">回消息中心</a></p>')
        sessions = sorted(self.sessions.values(), key=lambda s: s != current)
        sessions.extend(_Session(n, '浏览器', 0) for n in sorted(active - {s.number for s in sessions}))
        for session in sessions:
            label = f'{session.device} · {"设备" if self.trial else "登录"} {session.number}'
            bound = session.number in active
            if session == current:
                label += '（本机）'
                action = '<form method="post" action="/desk.html?logout"><button>退出登录</button></form>'
            else:
                action = (f'<form method="post" action="/devices"><button name="revoke" value="{session.number}" '
                          f'aria-label="撤销 {label}">{"撤销并停发" if bound else "撤销"}</button></form>')
            mins = ceil((session.end - now) / 60)
            detail = f'剩余约 {mins//60} 小时 {mins%60} 分钟' if session.end else '已离线'
            if bound:
                detail += ' · 演练已开启'
            rows.append(f'<section><div><strong>{label}</strong><small>{detail}</small></div>{action}</section>')
        page = _PAGE.format(title='登录设备', css=self.css, content=''.join(rows) + _CHECK)
        return _reply(start, 200, page.encode())

    def _identify(self, env):
        # 设备标记只在密码验证成功后匹配，不能用来恢复登录。
        marker = next((p.strip().partition('=')[2] for p in env.get('HTTP_COOKIE','').split(';')
                       if p.strip().startswith(_DEVICE+'=')), '')
        with closing(sqlite3.connect(self.registry)) as db, db:
            row = db.execute('SELECT number FROM devices WHERE digest=?', (sha256(marker.encode()).digest(),)).fetchone()
            if row:
                return row[0], None
            marker = secrets.token_urlsafe(32)
            number = db.execute('INSERT INTO devices(digest) VALUES (?)', (sha256(marker.encode()).digest(),)).lastrowid
            return number, f'{_DEVICE}={marker}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=2592000'

    def _revoke(self, number):
        if self.trial:
            self.trial.delivery.revoke(number)
            with closing(sqlite3.connect(self.registry)) as db, db:
                db.execute('DELETE FROM devices WHERE number=?', (number,))
        self.sessions = {k:s for k,s in self.sessions.items() if s.number != number}

    def __call__(self, env, start):
        try:
            return self._route(env, start)
        except sqlite3.Error:
            return _reply(start, 503)

    def _route(self, env, start):
        method, path = env['REQUEST_METHOD'], env['PATH_INFO']
        origin = env.get('HTTP_ORIGIN')
        if (env.get('wsgi.url_scheme') != 'https' or env.get('HTTP_HOST') != self.host
                or (method == 'POST' or origin is not None) and origin != 'https://' + self.host
                or env.get('HTTP_SEC_FETCH_SITE', 'none') not in ('none', 'same-origin')):
            return _reply(start, 403)
        query = env.get('QUERY_STRING', '')
        messages = path == _DESK and query in ('messages', 'login-messages')
        action = method == 'POST' and path == _DESK and query in ('login', 'login-messages', 'logout')
        valid_get = method == 'GET' and (path in _GET | {'/session', '/devices'} and not query
                                         or path == _DESK and query == 'messages')
        valid_post = method == 'POST' and path in _POST | {'/devices'} and not query
        delivery = self.trial and path == _DELIVERY and not query and method in ('GET','POST')
        if not (action or valid_get or valid_post or delivery):
            return _reply(start, 404)
        tokens = [part.strip().partition('=')[2] for part in env.get('HTTP_COOKIE', '').split(';')
                  if part.strip().startswith(_COOKIE + '=')]
        if len(tokens) > 1:
            return _reply(start, 400)
        token = tokens[0] if tokens else ''
        if action and query != 'logout':
            return self._login(env, start, token, messages)
        revoke = path == '/devices' and method == 'POST'
        if revoke:
            error, number = _form(env, 'revoke')
            if error or not re.fullmatch('[1-9][0-9]{0,17}', number):
                return _reply(start, error or 400)
        if delivery and method == 'POST':
            error, change = _form(env, 'mode')
            if error or change not in ('on','off'):
                return _reply(start, error or 400)
        with self.lock:
            now = self.clock()
            self.sessions = {k: s for k, s in self.sessions.items() if s.end > now}
            if action:
                if token in self.sessions:
                    self._revoke(self.sessions[token].number)
                return _reply(start, 303, Location=_DESK, Set_Cookie=_cookie('', 0))
            current = self.sessions.get(token)
            if not current:
                if path == _DESK:
                    return self._login_page(start, messages)
                if path == '/devices':
                    return _reply(start, 303, Location=_DESK)
                return _reply(start, 401)
            if messages:
                return _reply(start, 303, Location=_DESK + '#messages')
            if path == '/session':
                body = json.dumps(dict(remaining=ceil(current.end - now))).encode()
                return _reply(start, 200, body, 'application/json')
            if revoke:
                if int(number) != current.number:
                    self._revoke(int(number))
                return _reply(start, 303, Location='/devices')
            if path == '/devices':
                return self._devices(start, current, now)
            if delivery:
                queue = self.trial.delivery
                if method == 'POST':
                    if change == 'on':
                        queue.bind(current.number)
                    else:
                        queue.revoke(current.number)
                result = dict(device=current.number, enabled=current.number in queue.devices(),
                              rows=queue.status(), error=self.trial.delivery_error)
                return _reply(start, 200, json.dumps(result).encode(), 'application/json')
        return self.app(env, start)

    def _login(self, env, start, token, messages):
        error, password = _form(env, 'password')
        if error:
            return _reply(start, error)
        # 单用户共用失败窗口，不依赖代理提供的客户端 IP。校验串行，避免并发越过限额。
        with self.lock:
            now = self.clock()
            while self.failures and self.failures[0] + _WINDOW <= now:
                self.failures.popleft()
            if len(self.failures) >= 5:
                wait = ceil(self.failures[0] + _WINDOW - now)
                return self._login_page(start, messages, 429, f'尝试次数过多，请在 {wait} 秒后重试。', Retry_After=str(wait))
            if not secrets.compare_digest(_derive(password, self.salt), self.digest):
                self.failures.append(now)
                return self._login_page(start, messages, 401, '密码不正确，请重新输入。')
            self.failures.clear()
            self.sessions = {k: s for k, s in self.sessions.items() if s.end > now and k != token}
            fresh = secrets.token_urlsafe(32)
            device_cookie = None
            if self.trial:
                number, device_cookie = self._identify(env)
                self.sessions = {k:s for k,s in self.sessions.items() if s.number != number}
            else:
                self.number += 1
                number = self.number
            self.sessions[fresh] = _Session(number, _device(env.get('HTTP_USER_AGENT', '')), now + _TTL)
            location = _DESK + '#messages' if messages else _DESK
            return _reply(start, 303, Location=location, Set_Cookie=_cookie(fresh, _TTL), device_cookie=device_cookie)


def private_app(server, address, record, *, clock=monotonic):
    """只包已启动的 private=True 实例。一次性启动票和内部 Cookie 留在进程内。"""
    if getattr(server, 'private_gate', False) is not True:
        raise ValueError('需要独立的私有演练服务')
    host, port = server.server_address
    origin = f'http://127.0.0.1:{port}'
    if (host != '127.0.0.1' or server.socket.getsockname() != (host, port)
            or server.host != f'{host}:{port}'
            or not re.fullmatch(re.escape(origin) + r'/start/[A-Za-z0-9_-]+', server.start_url)):
        raise ValueError('需要固定回环入口')

    def bridge(env, start):
        method, path = env['REQUEST_METHOD'], env['PATH_INFO']
        # 仅通过会话核验后才可复用浏览器私有副本，退出后的条件请求同样返回 401。
        if path in _RESOURCES:
            asset = server.desk_assets.get(path)
            if not asset:
                return _reply(start, 404)
            raw, mime = asset
            tag = f'W/"{sha256(raw).hexdigest()}"'
            headers = dict(cache='private, no-cache', ETag=tag, Vary='Accept-Encoding')
            if env.get('HTTP_IF_NONE_MATCH') == tag:
                start('304 Not Modified', [('ETag',tag), ('Cache-Control',headers['cache']), ('Vary','Accept-Encoding')])
                return []
            if 'gzip' in env.get('HTTP_ACCEPT_ENCODING','').split(', '):
                raw = gzip.compress(raw, compresslevel=3, mtime=0)
                headers['Content_Encoding'] = 'gzip'
            return _reply(start, 200, raw, mime, **headers)
        headers = {'Cookie': cookie}
        body = None
        if method == 'POST':
            try:
                size = int(env.get('CONTENT_LENGTH', ''))
            except (TypeError, ValueError):
                return _reply(start, 400)
            if not 0 < size <= 4096:
                return _reply(start, 400)
            mime = env.get('CONTENT_TYPE', '')
            if mime != 'application/json':
                return _reply(start, 415)
            headers.update({'Origin': origin, 'Content-Type': mime})
            body = env['wsgi.input'].read(size)
            if len(body) != size:
                return _reply(start, 400)
        try:
            with closing(HTTPConnection(host, port, timeout=60)) as conn:
                conn.request(method, path, body, headers)
                response = conn.getresponse()
                if response.status not in (200, 204):
                    return _reply(start, response.status if 400 <= response.status <= 599 else 502)
                raw = response.read()
                mime = response.getheader('Content-Type', _HTML)
                if path == _DESK and 'gzip' in env.get('HTTP_ACCEPT_ENCODING','').split(', '):
                    return _reply(start, response.status, gzip.compress(raw, compresslevel=3, mtime=0), mime,
                                  Content_Encoding='gzip', Vary='Accept-Encoding')
                return _reply(start, response.status, raw, mime)
        except (HTTPException, OSError):
            return _reply(start, 502)

    gate = SafariGate(bridge, address, record, clock=clock, trial=server if server.delivery is not None else None)
    with closing(HTTPConnection(host, port, timeout=5)) as conn:
        conn.request('GET', urlsplit(server.start_url).path)
        response = conn.getresponse()
        cookie = response.getheader('Set-Cookie', '').partition(';')[0]
        if (response.status != 303 or response.getheader('Location') != _DESK
                or not re.fullmatch(r'office_[0-9a-f]{12}=[A-Za-z0-9_-]{43}', cookie)):
            raise ValueError('私有演练服务启动校验失败')
    return gate
