"""内存 WSGI 演练。只用文档 IP 和运行时随机口令。"""
from io import BytesIO
import json
from pathlib import Path
import secrets
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from urllib.parse import urlencode, urlsplit

from ashare import wealth_service
from ashare.wealth_safari import SafariGate, password_record, private_app


DEVICE_DOM = r"""
const assert = require('node:assert/strict');
const main = {hidden:false}, note = {}, again = {focus(){this.focused = true}}, on = {}, live = new Map(), asked = [], left = [];
const panel = {hidden:false, querySelector:s => s==='p' ? note : again};
const document = {hidden:false, body:{append(){}}, querySelector:() => main, createElement:() => panel,
  addEventListener:(name, fn) => on[name] = fn};
const addEventListener = document.addEventListener, location = {replace:url => left.push(url)};
let id = 0;
globalThis.setTimeout = (fn, ms) => (live.set(++id, [fn, ms]), id);
globalThis.clearTimeout = key => live.delete(key);
globalThis.fetch = () => new Promise((yes, no) => asked.push({yes, no}));
"""
DEVICE_CHECK = r"""
const settle = () => new Promise(setImmediate);
const good = {ok:true, status:200, json:async () => ({remaining:600})};
const answer = async fn => {fn(asked.at(-1)); await settle()};
const tick = () => [...live.values()][0][0]();
const back = hidden => {document.hidden = hidden; on.visibilitychange()};
const seen = () => [main.hidden, panel.hidden, live.size, left.length];
(async () => {
  on.pageshow(); await answer(r => r.yes(good)); assert.deepEqual(seen(), [false, true, 1, 0]);
  for (const fail of [r => r.no(TypeError('offline')), r => r.yes({ok:false, status:502})]) {
    again.focused = false; tick(); await answer(fail);
    assert.deepEqual(seen(), [true, false, 1, 0]);
    assert.ok(again.focused); assert.match(note.textContent, /已隐藏.*重试/);
    again.onclick(); await answer(r => r.yes(good)); assert.deepEqual(seen(), [false, true, 1, 0]);
  }
  tick(); const late = asked.at(-1); back(true); assert.deepEqual(seen(), [true, true, 0, 0]);
  back(false); late.yes(good); await settle(); assert.equal(main.hidden, true);
  await answer(r => r.yes(good)); assert.equal(main.hidden, false);
  tick(); const lost = asked.at(-1); on.pagehide(); lost.no(TypeError('aborted')); await settle();
  assert.deepEqual(seen(), [true, true, 0, 0]);
  on.pageshow(); await answer(r => r.yes({ok:false, status:401}));
  assert.equal(main.hidden, true); assert.deepEqual(left, ['/desk.html']);
})().catch(e => {console.error(e); process.exit(1)});
"""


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

    @unittest.skipUnless(shutil.which('node'), '需要 Node 运行设备页脚本')
    def test_device_page_offline_and_background(self):
        page = self.request('/devices', self.login())[2].decode()
        script = page.split('<script>')[1].split('</script>')[0]
        done = subprocess.run([shutil.which('node'), '-'], input=DEVICE_DOM + script + DEVICE_CHECK,
                              capture_output=True, encoding='utf8')
        self.assertFalse(done.returncode, done.stderr[-1500:])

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

    def test_originals_rejected_before_read_or_forward(self):
        cookie = self.login()
        for path, mime in (('/media', 'image/png'), ('/statement', 'text/csv')):
            with self.subTest(path=path):
                raw = b'local file'
                stream = BytesIO(raw)
                status, _, _ = self.request(path, cookie, post=True, raw=raw,
                                            CONTENT_TYPE=mime, **{'wsgi.input': stream})
                self.assertEqual(status, 404)
                self.assertEqual(stream.tell(), 0)
                self.assertFalse(self.calls)
        self.assertEqual(self.request('/book', cookie, post=True, raw=b'{"op":"read"}',
                                      CONTENT_TYPE='application/json')[0], 200)
        self.assertEqual(self.calls, ['/book'])

    def test_direct_market_only_revalidates_public_assets_after_login(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            quote = ['示例</script>甲', '行业', 1.5, None]
            payload = dict(cards=[dict(account='sample-office', label='仅演练')], gaps=0, unanswered=0,
                           marketDay='2026-12-25', quoteVersion='one', groups={'short':['sh600000']*2},
                           summary={'sh600000':quote, 'sh600004':['名单外', '', 0, 0]})
            (root/'office.json').write_text(json.dumps(payload))
            with wealth_service.local_server(root, root/'state.json', private=True, market_only=True,
                                             personal_data=root/'data') as server:
                thread = Thread(target=server.serve_forever, args=(0.02,))
                thread.start()
                try:
                    self.gate = private_app(server, '192.0.2.8', self.record, clock=lambda: self.now)
                    cookie = self.login()
                    status, headers, raw = self.request(cookie=cookie)
                    self.assertEqual((status, headers['Cache-Control']), (200, 'no-store'))
                    html = raw.decode()
                    self.assertIn('上涨 1', html)
                    self.assertIn('示例&lt;/script&gt;甲', html)
                    for marker in ('示例</script>', '名单外', 'trialBox', 'id="gate"'):
                        self.assertNotIn(marker, html)
                    for path in ('/desk.js', '/market-index.json'):
                        status, headers, raw = self.request(path, cookie)
                        self.assertEqual((status, headers['Cache-Control']), (200, 'private, no-cache'))
                        self.assertNotIn('仅演练'.encode(), raw)
                        tag = headers['ETag']
                        self.assertEqual(self.request(path, cookie, HTTP_IF_NONE_MATCH=tag)[::2], (304, b''))
                        self.assertEqual(self.request(path, HTTP_IF_NONE_MATCH=tag)[0], 401)
                    self.assertEqual(json.loads(raw), dict(marketDay='2026-12-25', quoteVersion='one', summary=payload['summary']))
                    (root/'market.json').write_text(json.dumps(dict(payload, quoteVersion='two')))
                    server.refresh()
                    self.assertEqual(self.request(path, cookie, HTTP_IF_NONE_MATCH=tag)[0], 200)
                finally:
                    server.shutdown()
                    thread.join()

    def test_personal_book_through_private_gate(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root/'office.json').write_text(json.dumps(dict(cards=[dict(account='sample-office')],
                media=[], summary={}, gaps=0, unanswered=0)))
            with wealth_service.local_server(root, root/'state.json', private=True, personal_data=root/'data') as server:
                thread = Thread(target=server.serve_forever, args=(0.02,))
                thread.start()
                try:
                    self.gate = private_app(server, '192.0.2.8', self.record, clock=lambda: self.now)
                    cookie = self.login()
                    for path, expected in [('/media', 404), ('/statement', 404), ('/book', 415)]:
                        stream = BytesIO(b'local only')
                        status, _, _ = self.request(path, cookie, post=True, raw=stream.getvalue(),
                            CONTENT_TYPE='text/csv', **{'wsgi.input': stream})
                        self.assertEqual((status, stream.tell()), (expected, 0))

                    def post(op, **args):
                        status, _, body = self.request('/book', cookie, post=True, CONTENT_TYPE='application/json',
                            raw=json.dumps(dict(op=op, **args)).encode())
                        self.assertEqual(status, 200)
                        return json.loads(body)

                    opening = dict(kind='open', at='2026-12-16 09:30:00', cash='15000', lots='')
                    fill = dict(kind='fill', at='2026-12-16 10:01:00', code='600000', side='买入',
                                qty='100', price='10', fee='5', deal='trade01', order='')
                    self.assertIn('error', post('preview', form=dict(opening, attachment='local only')))
                    self.assertIn('error', post('preview', form=opening, screenshot='local only'))
                    for form in (opening, fill):
                        signature = post('preview', form=form)['signature']
                        args = dict(form=form, signature=signature, confirmed=True)
                        self.assertIn('error', post('confirm', **dict(args, confirmed=False)))
                        self.assertEqual(post('confirm', **args)['result'], '已确认')
                        self.assertIn('error', post('confirm', **args))
                    cookie = self.login(cookie)
                    self.assertIn('重复', post('preview', form=fill)['error'])
                    reply = post('read')
                    state = reply['state']
                    self.assertEqual((state['version'], state['cash'], state['positions'], state['lots'][0]['cost']),
                                     (2, 1399500, {'sh600000': 100}, 100500))
                    self.assertIsNone(reply['simulation'])
                    self.assertFalse((root/'private-trial/sample-statement').exists())
                finally:
                    server.shutdown()
                    thread.join()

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
