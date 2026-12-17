"""内存 WSGI 演练。只用文档 IP 和运行时随机口令。"""
from io import BytesIO
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.parse import urlencode, urlsplit

from ashare import wealth_service
from ashare.wealth_safari import SafariGate, password_record, private_app


class SafariTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = secrets.token_urlsafe(24) + '临时 +&'
        cls.record = password_record(cls.password)

    def setUp(self):
        self.now = 1000
        self.calls = []

        def desk(env, start):
            self.calls.append(env['PATH_INFO'])
            start('200 OK', [('Cache-Control', 'no-store')])
            return [b'<section id="messages">sample</section>']

        self.gate = SafariGate(desk, '192.0.2.8', self.record, clock=lambda: self.now)

    def request(self, url='/desk.html', cookie='', *, post=False, raw=b'', **changes):
        target = urlsplit(url)
        env = {'wsgi.url_scheme': 'https', 'HTTP_HOST': '192.0.2.8', 'HTTP_COOKIE': cookie,
               'REQUEST_METHOD': 'POST' if post else 'GET', 'PATH_INFO': target.path,
               'QUERY_STRING': target.query, 'wsgi.input': BytesIO(raw),
               'CONTENT_TYPE': 'application/x-www-form-urlencoded', 'CONTENT_LENGTH': str(len(raw))}
        if post:
            env['HTTP_ORIGIN'] = 'https://192.0.2.8'
        env.update(changes)
        response = {}

        def start(status, headers):
            response.update(status=int(status[:3]), headers=dict(headers))

        body = b''.join(self.gate(env, start))
        return response['status'], response['headers'], body

    def login(self, cookie='', messages=False, **changes):
        raw = urlencode({'password': self.password}).encode()
        url = '/desk.html?login-messages' if messages else '/desk.html?login'
        status, headers, _ = self.request(url, cookie, post=True, raw=raw, **changes)
        self.assertEqual(status, 303)
        self.assertEqual(headers['Location'], '/desk.html#messages' if messages else '/desk.html')
        self.assertEqual(headers['Cache-Control'], 'no-store')
        value, *flags = headers['Set-Cookie'].split('; ')
        self.assertTrue(value.startswith('__Host-wealth='))
        self.assertEqual(set(flags), {'Secure', 'HttpOnly', 'SameSite=Strict', 'Path=/', 'Max-Age=43200'})
        return value

    def test_independent_launch_and_logout(self):
        safari = self.login()
        status, headers, body = self.request('/desk.html#messages')
        self.assertEqual(status, 200)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertIn(b'action="/desk.html?login"', body)
        self.assertNotIn(b'sample', body)
        self.assertEqual(self.request('/quotes.js')[0], 401)
        self.assertFalse(self.calls)
        home = self.login()
        self.assertIn(b'id="messages"', self.request('/desk.html#messages', home)[2])
        status, headers, _ = self.request('/desk.html?logout', home, post=True)
        self.assertEqual(status, 303)
        self.assertIn('Max-Age=0', headers['Set-Cookie'])
        self.assertEqual(self.request('/office', home, post=True)[0], 401)
        self.assertEqual(self.request('/office', safari, post=True)[0], 200)

    def test_messages_and_revocation(self):
        url = '/desk.html?messages'
        self.assertIn(b'action="/desk.html?login-messages"', self.request(url)[2])
        wrong = self.request('/desk.html?login-messages', post=True, raw=b'password=x')
        self.assertEqual(wrong[0], 401)
        self.assertIn(b'action="/desk.html?login-messages"', wrong[2])
        first = self.login(messages=True, HTTP_USER_AGENT='iPhone <script>bad()</script>')
        self.assertEqual(self.request(url, first)[1]['Location'], '/desk.html#messages')
        self.now += 3600
        second = self.login(HTTP_USER_AGENT='Windows')
        page = self.request('/devices', second)[2].decode()
        self.assertIn('Windows · 登录 2（本机）', page)
        self.assertIn('iPhone · 登录 1', page)
        self.assertNotIn('bad()', page)
        for value in (first, second):
            self.assertNotIn(value.split('=')[1], page)
        self.assertEqual(json.loads(self.request('/session', first)[2]), {'remaining':39600})
        self.assertEqual(self.request('/devices', second, post=True, raw=b'revoke=1', HTTP_ORIGIN='null')[0], 403)
        self.assertEqual(self.request('/session', first)[0], 200)
        self.assertEqual(self.request('/devices', second, post=True, raw=b'revoke=1')[1]['Location'], '/devices')
        refreshed = self.request('/devices', second)[2].decode()
        self.assertNotIn('iPhone · 登录 1', refreshed)
        self.assertNotIn('name="revoke"', refreshed)
        self.assertIn('Windows · 登录 2（本机）', refreshed)
        self.assertEqual(self.request('/session', first)[0], 401)
        self.assertEqual(self.request('/book', first, post=True)[0], 401)
        self.assertEqual(json.loads(self.request('/session', second)[2]), {'remaining':43200})

    def test_rotation_and_absolute_expiry(self):
        first = self.login()
        second = self.login(first)
        self.assertEqual(self.request('/quotes.js', first)[0], 401)
        self.now += 43199
        self.assertEqual(self.request('/quotes.js', second)[0], 200)
        self.assertEqual(json.loads(self.request('/session', second)[2]), {'remaining':1})
        self.now += 1
        self.assertEqual(self.request('/session', second)[0], 401)
        self.assertEqual(self.request('/quotes.js', second)[0], 401)
        self.assertIn(b'type="password"', self.request(cookie=second)[2])

    def test_failure_window(self):
        wrong = urlencode({'password': secrets.token_hex(16)}).encode()
        for _ in range(5):
            self.assertEqual(self.request('/desk.html?login', post=True, raw=wrong)[0], 401)
        self.now += 299
        status, headers, _ = self.request('/desk.html?login', post=True, raw=wrong)
        self.assertEqual((status, headers['Retry-After']), (429, '1'))
        self.now += 1
        self.login()

    def test_host_origin_and_routes(self):
        cookie = self.login()
        for changes in ({'HTTP_ORIGIN': None}, {'HTTP_ORIGIN': 'null'}, {'HTTP_HOST': '192.0.2.9'},
                        {'HTTP_ORIGIN': 'https://192.0.2.9'}, {'HTTP_SEC_FETCH_SITE': 'cross-site'},
                        {'wsgi.url_scheme': 'http', 'HTTP_X_FORWARDED_PROTO': 'https'}):
            for url in ('/desk.html?login', '/desk.html?logout', '/office', '/devices', '/exception'):
                self.assertEqual(self.request(url, cookie, post=True, **changes)[0], 403)
        self.assertEqual(self.request('/desk.html?logout', cookie)[0], 404)
        self.assertEqual(self.request('/start/example', cookie)[0], 404)
        self.assertEqual(self.request('/desk.html?login&next=//example.org', cookie, post=True)[0], 404)
        self.assertEqual(self.request('/desk.html?login', post=True, raw=b'password=a&password=b')[0], 400)
        self.assertEqual(self.request('/office', cookie + '; ' + cookie, post=True)[0], 400)
        self.assertFalse(self.calls)

    def test_private_service(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'office.json').write_text(json.dumps(dict(cards=[dict(account='sample-office')],
                media=[], summary={}, gaps=0, unanswered=0)))
            (root/'quotes.js').write_bytes(b'// sample quotes')
            state = root/'state.json'
            with wealth_service.local_server(root, state) as local:
                with self.assertRaises(ValueError):
                    private_app(local, '192.0.2.8', self.record)
            (root/'state.chat.json').write_text('unreadable local conversation')
            with wealth_service.local_server(root, state, private=True) as server:
                thread = Thread(target=server.serve_forever, args=(0.02,))
                thread.start()
                try:
                    self.gate = private_app(server, '192.0.2.8', self.record, clock=lambda: self.now)
                    with self.assertRaises(ValueError):
                        private_app(server, '192.0.2.8', self.record)
                    cookie = self.login()
                    status, headers, body = self.request(cookie=cookie)
                    self.assertEqual(status, 200)
                    self.assertIn(b'id="app"', body)
                    self.assertNotIn('Set-Cookie', headers)
                    for marker in (b'/start/', b'office_', server.host.encode()):
                        self.assertNotIn(marker, body)
                    self.assertEqual(self.request('/quotes.js', cookie)[2], b'// sample quotes')
                    def post(path, **data):
                        return self.request(path, cookie, post=True, CONTENT_TYPE='application/json',
                                            raw=json.dumps(data).encode(), HTTP_X_FORWARDED_HOST='invalid')
                    self.assertEqual(post('/office', op='state')[0], 200)
                    self.assertEqual(post('/office', op='interpret')[0], 403)
                    self.assertEqual(post('/memory', op='read')[0], 404)
                    self.assertEqual(post('/book', op='read')[0], 200)
                    self.assertEqual(json.loads(post('/exception', action='read')[2])['scene'], 'pause')
                    self.assertTrue((root/'private-trial/sample-exceptions.db').exists())
                    self.assertFalse((root/'private-trial/state.chat.json').exists())
                    self.now += 43200
                    self.assertEqual(post('/exception', action='read')[0], 401)
                finally:
                    server.shutdown()
                    thread.join()
