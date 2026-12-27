"""样例工作台与独立登录后的个人账本。"""
import csv
from datetime import datetime
import math
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import socket
import sqlite3
import threading
from time import monotonic
import webbrowser

from .wealth_assistant import desk_reading, interpret
from . import wealth_push
from .wealth_feed import inputs
from .wealth_media import MAX_UPLOAD, upload
from .wealth_policy import close_protection
from .wealth_statement import Ledger, PERSONAL_INSTRUMENTS, SAMPLE_ETFS
from .wealth_tasks import Office
from .wealth_trial import budget_comparison, message_replay
from .web_wealth import dashboard


def _desk_tape(root, codes, market_day, now):
    """可见名单共读一遍分钟档，保留漏采间隔，绝不从账本估值补报价。"""
    from . import minute, wealth_market, exchange_calendar
    from .wealth_trial import ROUTINE
    if (not isinstance(codes, list) or len(codes) > 12 or
            any(not isinstance(c, str) or not re.fullmatch(r'(sh|sz|bj)[0-9]{6}', c) for c in codes)):
        raise ValueError('请核对行情代码')
    now = now.astimezone(minute.BJ)
    session = exchange_calendar.is_session(now.date())
    hm = now.strftime('%H:%M')
    day = str(now.date()) if session and hm >= '09:30' else market_day
    phase = ('日历待核' if session is None else '休市' if not session else '盘前' if hm < '09:30'
             else '收盘' if hm >= '15:00' else '午间' if '11:30' <= hm < '13:00' else '盘中')
    rows = {code: [] for code in codes}
    last, refs = {}, {}
    folder = root/'minute'/day
    if rows and folder.is_dir() and day <= str(now.date()):
        for i, slot in enumerate(minute.SLOTS):
            at = datetime.fromisoformat(day+'T'+slot).replace(tzinfo=minute.BJ)
            if at > now:
                break
            samples, _ = minute._slot(folder, slot)
            for code in rows.keys() & samples.keys():
                sample = samples[code]
                prior, previous = last.get(code, (-2, None))
                row, _ = wealth_market.quote(sample, at, previous, prior == i-1)
                if not row or datetime.fromisoformat(row['collected_at']) > now:
                    continue
                last[code] = i, row
                ref = sample.get('preclose')
                if type(ref) in (float, int) and math.isfinite(ref) and ref > 0:
                    refs[code] = ref
                rows[code].append([i, slot, row['price'], row.get('delta_volume'), row['volume'], row['amount']])
    return dict(day=day, phase=phase, routine=ROUTINE if session else {}, rows=rows, refs=refs)


def local_server(folder, state, *, public_ai=False, archives=None, push=None, private=False,
                 trial_transport=None, personal_data=None, market_only=False, desk_ai=False):
    if personal_data is not None and (not private or trial_transport is not None):
        raise ValueError('个人账本仅限独立登录入口')
    if trial_transport is not None and (not private or push is not None):
        raise ValueError('推送演练只在独立登录样例中使用虚构订阅')
    if private:
        if public_ai:
            raise ValueError('登录演练只使用隔离样例')
        state = state.parent/'private-trial'/state.name
        state.parent.mkdir(exist_ok=True)
    data = inputs(folder, archives)
    data['privateGate'] = private
    delivery = None
    if trial_transport is not None:
        from .wealth_push_trial import TrialDelivery
        delivery = TrialDelivery(state.parent, trial_transport)
        data['trialDelivery'] = True
    data['localHistory'] = not private
    data['publicAI'] = public_ai
    data['ledger'] = True
    data['personalBook'] = personal_data is not None
    def can_read_market():
        return (desk_ai and private and not market_only and personal_data is not None and
                all((personal_data.parent/f'{name}_enabled').is_file()
                    for name in ('formal', 'independent', 'personal_book', 'relay')))
    data['deskAI'] = can_read_market()
    if market_only:
        data['marketOnly'] = True
    data['sampleFunds'] = list(SAMPLE_ETFS)
    if data['personalBook']:
        data['units'] = {code: item.unit for code, item in PERSONAL_INSTRUMENTS.items()}
    if push:
        data['pushKey'], subscriptions = push
    if data.get('replay') and data.get('cards'):
        data['budgets'] = budget_comparison(data)
        final = data['cards'][-1]
        ledger = data['replay']['ledger']
        if (final['label']=='收盘对账' and final['reconciliation']=='已核对' and ledger[-1]['kind']=='mark'
                and ledger[-1]['at']==final['at']):
            # 旧版 mark 未存观察类型，仅为明确标为收盘对账的虚构档补充试算口径。
            data['closeProtection'] = close_protection(final['account'], final['at'],
                                                       ledger[:-1]+[dict(ledger[-1],observation='收盘')])
    if data.get('messages'):
        data['messageReplay'] = message_replay(data['cards'])
        del data['messages']
    ledger = Ledger(state.parent, archives, personal_data=personal_data)
    def render(current):
        return dashboard({k:v for k,v in current.items() if k not in ('replay','exits','industry')}).encode()

    page = render(data)
    office = Office(state, data, history=not private)
    ticket = secrets.token_urlsafe(32)
    cookie = 'office_' + secrets.token_hex(6) + '=' + secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def allowed(self):
            return (self.headers.get('Host')==server.host and
                    cookie in self.headers.get('Cookie','').split('; '))

        def send(self, content, mime):
            self.send_response(200)
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(content)))
            self.send_header('Content-Security-Policy', "default-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            nonlocal ticket
            if ticket and self.path=='/start/'+ticket and self.headers.get('Host')==server.host:
                ticket = None
                self.send_response(303)
                self.send_header('Location','/desk.html')
                self.send_header('Cache-Control','no-store')
                self.send_header('Referrer-Policy','no-referrer')
                self.send_header('Set-Cookie',cookie+'; HttpOnly; SameSite=Strict; Path=/')
                self.end_headers()
            elif not self.allowed():
                self.send_error(403)
            elif self.path=='/desk.html?messages':
                self.send_response(303)
                self.send_header('Location','/desk.html#messages')
                self.end_headers()
            elif self.path=='/desk.html':
                self.send(server.page,'text/html; charset=utf-8')
            elif push and (asset := wealth_push.asset(self.path)):
                self.send(*asset)
            elif self.path=='/quotes.js':
                self.send((folder/'quotes.js').read_bytes(),'text/javascript; charset=utf-8')
            elif self.path=='/favicon.ico':
                self.send_response(204)
                self.end_headers()
            else:
                self.send_error(404)

        def reject_upload(self, status):
            # Windows 关闭还有未读正文的连接时可能重置已发出的错误响应。
            self.send_error(status)
            self.connection.shutdown(socket.SHUT_WR)
            deadline = monotonic() + 1
            remaining = MAX_UPLOAD
            while remaining and (timeout := deadline - monotonic()) > 0:
                self.connection.settimeout(timeout)
                try:
                    chunk = self.rfile.read1(min(65536, remaining))
                except (TimeoutError, ConnectionError):
                    break
                if not chunk:
                    break
                remaining -= len(chunk)

        def do_POST(self):
            media = self.path=='/media'
            statement = self.path=='/statement'
            if private and (media or statement):
                self.reject_upload(403)
                return
            subscription = push and self.path=='/wealth-push/subscription'
            history = not private and self.path=='/memory'
            mime = self.headers.get('Content-Type')
            if not (self.allowed() and self.headers.get('Origin')=='http://'+server.host
                    and (media or statement and mime=='text/csv' or (subscription or history or self.path in ('/office','/book','/exception')) and mime=='application/json')):
                self.reject_upload(403)
                return
            try:
                size = int(self.headers['Content-Length'])
            except (ValueError, TypeError):
                size = 0
            if not 0<size<=(MAX_UPLOAD if media else 524288 if statement else 4096):
                self.reject_upload(400)
                return
            try:
                raw = self.rfile.read(size)
                if market_only and (self.path,json.loads(raw).get('op')) not in {
                        ('/book','read'), ('/office','desk-tape'), ('/office','state')}:
                    reply = dict(error='行情只读，暂未开放写入')
                    return self.send(json.dumps(reply, ensure_ascii=False).encode(),'application/json')
                if history:
                    reply = office.history_request(json.loads(raw))
                elif self.path=='/exception':
                    from .wealth_exception import handle
                    reply = handle(state.parent, json.loads(raw), office=office)
                elif subscription:
                    subscriptions.apply(json.loads(raw))
                    reply = dict(ok=True)
                elif media:
                    reply = upload(mime, raw)
                elif statement or self.path=='/book':
                    try:
                        reply = ledger.dispatch(raw, statement)
                    except (OSError, csv.Error, UnicodeError, json.JSONDecodeError):
                        reply = dict(error='读取或保存失败，请刷新核对账本，检查文件格式与目录权限')
                    except ValueError as exc:
                        reply = dict(error=str(exc))
                else:
                    req = json.loads(raw)
                    if req['op']=='desk-tape' and personal_data is not None:
                        from . import wealth_policy
                        reply = _desk_tape(personal_data, req['codes'], office.data['marketDay'],
                                           wealth_policy.datetime.now(wealth_policy.BJ))
                    elif req['op']=='desk-reading':
                        if not can_read_market():
                            return self.send_error(403)
                        from . import wealth_policy
                        current = office.data
                        if set(req) != {'op','code','topic','day','phase','marketDay'}:
                            raise ValueError('仅接受标的、行情主题和资料时段')
                        now = wealth_policy.datetime.now(wealth_policy.BJ)
                        tape = _desk_tape(personal_data, [req['code']], current['marketDay'], now)
                        if (req['day'], req['phase'], req['marketDay']) != (str(now.date()), tape['phase'], current['marketDay']):
                            reply = dict(error='时段或收盘资料已更新，请刷新后再问。')
                        else:
                            reply = desk_reading(current, tape, req['code'], req['topic'], now)
                    elif req['op']=='interpret':
                        if not public_ai:
                            self.send_error(403)
                            return
                        reply = interpret(data, req)
                        if not private:
                            office.record('解读'+req.get('topic','涨跌与资金'), reply)
                    else:
                        reply = office.dispatch(req)
            except (ValueError, TypeError, IndexError, KeyError, AttributeError):
                self.send_error(400)
                return
            except (OSError, sqlite3.Error):
                self.send_error(503)
                return
            self.send(json.dumps(reply, ensure_ascii=False).encode(),'application/json')

    server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.host = '127.0.0.1:'+str(server.server_port)
    server.start_url = 'http://'+server.host+'/start/'+ticket
    server.office = office
    server.private_gate = private
    server.delivery = delivery
    server.delivery_error = ''
    server.page = page
    server.archive_source = lambda: archives
    def refresh():
        current = server.archive_source()
        updated = inputs(folder,current)
        if (updated.get('events'),updated.get('quoteVersion')) != (office.data.get('events'),office.data.get('quoteVersion')):
            updated.pop('messages',None)
            updated = {**data,**updated}
            content = render(updated)
            office.event(updated)
            ledger.archives = current
            server.page = content
        return office.data
    server.refresh = refresh
    return server


def run(server):
    stop = threading.Event()

    def deliver():
        # 只读隔离目录的完整演练事件流，重启时可从已提交快照续办。
        source = server.office.path.parent/'trial-events.json'
        while not stop.is_set():
            try:
                events = json.loads(source.read_bytes()) if source.exists() else None
                if events is not None and not isinstance(events, list):
                    raise ValueError('演练事件应为列表')
                server.delivery.tick(events)
                server.delivery_error = ''
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                server.delivery_error = '演练事件格式有误，已暂停发送，修正后自动复核。'
            except (OSError, sqlite3.Error):
                server.delivery_error = '无法读写演练记录，正在自动重试。'
            stop.wait(1)

    def work():
        due = monotonic()+60
        while not stop.is_set():
            if monotonic()>=due:
                due = monotonic()+60
                try:
                    server.office.expire()
                    if server.refresh:
                        server.refresh()
                except (OSError, ValueError, KeyError, EOFError, TypeError) as exc:
                    with server.office.lock:
                        server.office.save('更新失败', f'{type(exc).__name__}，保留上次任务资料，稍后重试')
            if not server.office.step():
                stop.wait(1)

    workers = [threading.Thread(target=work, daemon=True)]
    if server.delivery is not None:
        workers.append(threading.Thread(target=deliver, daemon=True))
    for worker in workers:
        worker.start()
    try:
        server.serve_forever()
    finally:
        stop.set()
        for worker in workers:
            worker.join()
        server.server_close()


if __name__=='__main__':
    import argparse
    from scripts import release
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--public-ai', action='store_true', help='允许手动请求匿名收盘行情解读')
    parser.add_argument('--archives',type=Path,help='只读 W02 版本目录，自动刷新后台任务')
    args = parser.parse_args()
    folder = args.folder.resolve()
    release.isolated(folder)
    with release.exclusive(folder):
        service = local_server(folder, folder/'trial-state.json', public_ai=args.public_ai,
                               archives=args.archives.resolve() if args.archives else None)
        threading.Timer(.2, webbrowser.open, args=(service.start_url,)).start()
        try:
            run(service)
        except KeyboardInterrupt:
            pass
