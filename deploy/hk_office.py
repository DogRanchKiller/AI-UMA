"""香港内部财富助手。私有任务定时读取金融中心封存档，仅监听本机回环地址。"""
from datetime import datetime
import fcntl
import json
import os
import sys
import threading
from wsgiref.simple_server import make_server

from hk_wealth import ROOT
from ashare import wealth_safari, wealth_service


def archives():
    sources = [ROOT/'continuation', ROOT/'feed']
    if (ROOT/'state/formal_enabled').is_file():
        sources.insert(0,ROOT/'state')
    for base in sources:
        path = base/'data/acceptance/wealth/W02/hongkong'
        if next(path.glob('????-??-??/*.json.gz'),None):
            return path
    return None


def login_bridge(server, record, address, port=18631):
    gate = wealth_safari.private_app(server,address,record)

    def bridge(env,start):
        if env.get('REMOTE_ADDR')=='127.0.0.1' and env.get('HTTP_X_FORWARDED_PROTO')=='https':
            env['wsgi.url_scheme']='https'
        return gate(env,start)

    return make_server('127.0.0.1',port,bridge)


def main(*, market_only=False):
    os.umask(0o077)
    folder = ROOT/'office'
    with (folder/'backend.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return
        formal = ROOT/'state'
        personal = all((formal/f'{name}_enabled').is_file() for name in ('formal','independent','personal_book'))
        server = wealth_service.local_server(folder, folder/'desk.json', private=True, archives=archives(),
                                             personal_data=formal/'data' if personal or market_only else None,
                                             market_only=market_only, desk_ai=personal and not market_only)
        server.archive_source = archives
        address,port = server.server_address
        if address != '127.0.0.1':
            raise RuntimeError('财富助手内部监听地址错误')
        state = dict(pid=os.getpid(),port=port,started=datetime.now().astimezone().isoformat())
        (folder/'backend.json').write_text(json.dumps(state))
        config = folder/'gate.bin'
        worker = threading.Thread(target=wealth_service.run,args=(server,),daemon=True)
        worker.start()
        # 旧试跑退场后后台也可能由 cron 启动，没有可供重启的临时 systemd 单元。
        while not config.exists():
            worker.join(3)
            if not worker.is_alive():
                raise RuntimeError('财富后台已退出')
        raw = config.read_bytes()
        if len(raw)!=48 or config.stat().st_mode & 0o077:
            raise ValueError('请核对独立登录配置和权限')
        with login_bridge(server,(raw[:16],raw[16:]),(folder/'gate-host').read_text().strip()) as gateway:
            gateway.timeout = 3
            while worker.is_alive():
                gateway.handle_request()
            raise RuntimeError('财富后台已退出')


if __name__=='__main__':
    if sys.argv[1:]==['setup']:
        from ipaddress import ip_address
        os.umask(0o077)
        host = str(ip_address(sys.stdin.buffer.readline(64).strip().decode('ascii')))
        record = sys.stdin.buffer.read(49)
        if len(record)!=48:
            raise SystemExit('独立登录配置不完整')
        folder = ROOT/'office'
        if (folder/'gate.bin').exists():
            raise SystemExit('已设置，保留原配置')
        (folder/'gate-host').write_text(host)
        pending = folder/'gate.pending'
        with pending.open('xb') as f:
            f.write(record)
        pending.replace(folder/'gate.bin')
        print('已保存独立登录校验值。仅在香港本机接受 HTTPS 代理请求。')
    else:
        main(market_only=sys.argv[1:]==['--market-only'])
