"""独立的脱敏账户核对与单笔影子预演。没有券商写入接口。"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import broker_account, paths, trade_orders, trade_risk

BJ = timezone(timedelta(hours=8))
FINAL = {'filled', 'cancelled', 'rejected', 'expired'}
LABEL = {'submitted': '模拟提交待回读', 'accepted': '已接受', 'partial': '部分成交',
         'filled': '全部成交', 'cancelled': '已撤余单', 'rejected': '被拒',
         'unknown': '状态未知，暂停', 'expired': '已到期'}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('重复字段')
    return result


def _parse(text):
    value = json.loads(text, object_pairs_hook=_unique)
    if not isinstance(value, dict):
        raise ValueError('需要对象')
    return value


def _load(file):
    return _parse(file.read_text('utf-8-sig'))


def _digest(data):
    raw = json.dumps(data, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _compare(old, new):
    """同一日全量重查，不能用空表抹掉已知回报。只处理普通现金账户。"""
    if not old:
        return
    before, after = (datetime.fromisoformat(s['asof']) for s in (old, new))
    if old['account'] != new['account'] or after < before or (after == before and old != new):
        raise ValueError('账户或时点冲突')
    same_day = before.date() == after.date()
    if not same_day:
        if any(o['status'] not in FINAL for o in old['orders']):
            raise ValueError('跨日余单待核')
    orders = {o['id']: o for o in new['orders']}
    for prior in old['orders'] if same_day else ():
        order = orders.get(prior['id'])
        if (not order or any(order[k] != prior[k] for k in ('side', 'code', 'price', 'qty'))
                or prior['status'] in FINAL and order != prior
                or prior['status'] == 'accepted' and order['status'] == 'rejected'):
            raise ValueError('委托回读冲突')
    fills = {f['id']: f for f in new['fills']}
    for fill in old['fills'] if same_day else ():
        if fills.pop(fill['id'], None) != fill:
            raise ValueError('成交回读冲突')
    cash = old['cash']
    positions = {p['code']: p['qty'] for p in old['positions']}
    for fill in fills.values():
        if datetime.fromisoformat(fill['at']) < before:
            raise ValueError('成交时间与快照冲突')
        order = orders[fill['order_id']]
        delta = fill['qty'] * (1 if order['side'] == 'buy' else -1)
        code = order['code']
        positions[code] = positions.get(code, 0) + delta
        cash -= delta * fill['price'] + fill['fee'] + fill['tax']
    if cash != new['cash'] or {c: q for c, q in positions.items() if q} != {
            p['code']: p['qty'] for p in new['positions'] if p['qty']}:
        raise ValueError('资金或持仓差异')


def projection(base, order, fee):
    """每次从封存快照按累计成交重算，不把模拟持仓写回账户。"""
    position = next((p for p in base['positions'] if p['code'] == order['code']), {})
    buy = order['side'] == 'buy'
    filled = order['filled']
    gross = sum(f['price'] * f['qty'] for f in order['fills'])
    paid = sum(f['fee'] + f['tax'] for f in order['fills'])
    cash_delta = (-gross if buy else gross) - paid
    open_qty = 0 if order['status'] in FINAL else order['qty'] - filled
    reserved = open_qty * order['price'] + max(0, fee - paid) if buy and open_qty else 0
    qty = position.get('qty', 0) + (filled if buy else -filled)
    sellable = position.get('sellable', 0) - (0 if buy else filled + open_qty)
    free = base['available'] + cash_delta - reserved
    if min(qty, sellable, free) < 0:
        raise ValueError('成交后余额异常')
    return dict(cash=base['cash'] + cash_delta, available=free, reserved=reserved,
                qty=qty, sellable=sellable, gross=gross, fees=paid, open_qty=open_qty)


class Journal:
    """每个序号独占写一次，通知与对应业务事件一起保存。"""

    def __init__(self, root, now):
        if now.utcoffset() is None:
            raise ValueError('时间缺少时区')
        self.root, self.now = root, now.astimezone(BJ)
        self.seq, self.head = 0, ''
        self.state = dict(account=None, paused=False, sync_error=False, report_error=False,
                          plan=None, order=None, shadow=None)
        self.pending = {}
        self.history = []
        folder = root / 'events'
        for file in sorted(folder.iterdir()) if folder.exists() else ():
            if file.suffix != '.json':
                continue
            event = _load(file)
            digest = event.pop('digest')
            if (file.name != f'{self.seq+1:09}.json' or event['prev'] != self.head
                    or _digest(event) != digest):
                raise ValueError('审计记录不连续或损坏')
            self._apply(event, digest)

    def _apply(self, event, digest):
        if datetime.fromisoformat(event['at']) > self.now:
            raise ValueError('本机时间早于已保存事件')
        self.seq += 1
        self.history.append(event)
        self.head = digest
        self.state.update(event['changes'])
        if event['kind'] == 'ack':
            self.pending.pop(event['ack'])
        else:
            self.pending[self.seq] = event['kind']

    def record(self, kind, *, ack=None, **changes):
        event = dict(prev=self.head, at=self.now.isoformat(), kind=kind, changes=changes, ack=ack)
        digest = _digest(event)
        folder = self.root / 'events'
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
            tmp = Path(f.name)
            try:
                f.write(json.dumps(dict(event, digest=digest), allow_nan=False).encode())
                f.flush()
                os.fsync(f.fileno())
            except BaseException:
                f.close()
                tmp.unlink(missing_ok=True)
                raise
        try:
            os.link(tmp, folder / f'{self.seq+1:09}.json')
        finally:
            tmp.unlink(missing_ok=True)
        self._apply(event, digest)

    def sync(self, adapter):
        old = self.state['account']
        try:
            snapshot = adapter.snapshot(self.now)
            if self.state['sync_error'] and old and datetime.fromisoformat(snapshot['asof']) <= datetime.fromisoformat(old['asof']):
                raise ValueError('需要更新的快照')
            _compare(old, snapshot)
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            self.record('账户核对失败', sync_error=True, plan=None)
            raise ValueError('账户核对失败') from None
        if snapshot != old or self.state['sync_error']:
            uncertain = any(o['status'] == 'unknown' for o in snapshot['orders'])
            self.record('账户有未知委托' if uncertain else '已同步脱敏快照',
                        account=snapshot, sync_error=False, plan=None)

    def blockers(self):
        s = self.state
        reasons = []
        if s['paused']:
            reasons.append('手动暂停')
        if s['sync_error'] or not s['account']:
            reasons.append('需重新同步')
        elif not 0 <= (self.now - datetime.fromisoformat(s['account']['asof'])).total_seconds() <= 120:
            reasons.append('快照过期或时间异常')
        elif any(o['status'] not in FINAL for o in s['account']['orders']):
            reasons.append('账户委托待核')
        if s['report_error'] or s['order'] and s['order']['status'] not in FINAL:
            reasons.append('影子委托待回读')
        elif s['order'] and s['order']['created_at'][:10] == self.now.date().isoformat():
            reasons.append('当日已预演一笔')
        return reasons

    def prepare(self, file):
        # 先撤销旧版，缺文件、模型超时或解析失败均不能沿用昨日决定。
        if self.state['plan']:
            self.record('旧计划失效', plan=None)
        self._prepare(_load(file))

    def _prepare(self, request, *, proof=None, account=None):
        if set(request) != {'plan', 'quote', 'decision'}:
            raise ValueError('输入不完整')
        d = request['decision']
        if (not isinstance(d, dict) or set(d) != {'action', 'market_choice', 'evidence', 'counter', 'invalid', 'missing'}
                or d['action'] not in ('buy', 'sell', 'wait', 'cash', 'pause')
                or not all(isinstance(d[k], str) and 0 < len(d[k].strip()) <= 300
                           for k in ('evidence', 'counter', 'invalid'))
                or not isinstance(d['missing'], list) or not all(isinstance(v, str) for v in d['missing'])):
            raise ValueError('决策格式错误')
        from . import board
        market = d['market_choice']
        if market is not None and (not isinstance(market, str) or not market.isascii() or not board.is_main(market)):
            raise ValueError('市场首选无效')
        if d['action'] == 'pause':
            self.record('决策暂停', paused=True, decision=d, plan=None)
            return
        if d['missing'] or d['action'] in ('wait', 'cash'):
            self.record('资料不足' if d['missing'] else d['action'], decision=d, plan=None)
            return
        if (self.blockers() or not isinstance(request['plan'], dict)
                or d['action'] == 'buy' and market != request['plan'].get('code')
                or request['plan'].get('side') != d['action']):
            raise ValueError('条件不满足')
        policy = _load(self.root / 'policy.json')
        if account is None:
            if self.state.get('source') and self.state['order']:
                raise ValueError('跨日影子组合须使用连续决策入口')
            account = self.state['account']
        risk = trade_risk.check_plan(request['plan'], account, request['quote'], policy, self.now)
        if not risk['allowed']:
            self.record('风控拦截', risk=risk, decision=d, plan=None)
            return
        sealed = dict(request, policy=policy, snapshot=_digest(self.state['account']), version=self.seq+1, risk=risk)
        if proof is not None:
            sealed.update(proof=proof, portfolio=account)
        self.record('影子计划已封存', decision=d, risk=risk, plan=sealed)

    def shadow(self):
        s = self.state
        sealed, account = s['plan'], s['account']
        if self.blockers() or not sealed or sealed['snapshot'] != _digest(account):
            raise ValueError('需要重新核对')
        if 'proof' in sealed:
            from . import trade_cycle
            try:
                trade_cycle.verify(self, sealed)
            except (OSError, KeyError, TypeError, ValueError, OverflowError):
                self.record('市场证据失效', plan=None)
                raise ValueError('需重新研究') from None
            account = sealed['portfolio']
        policy = _load(self.root / 'policy.json')
        risk = trade_risk.check_plan(sealed['plan'], account, sealed['quote'], policy, self.now)
        if not risk['allowed'] or _digest(policy) != _digest(sealed['policy']):
            self.record('风控拦截', plan=None, risk=risk)
            return
        order = trade_orders.create_order(sealed['plan'], f"S{sealed['version']}", self.now)
        self.record(LABEL['submitted'], order=order, base=account, estimate=risk['fee'], plan=None,
                    source=sealed.get('proof'), prev=sealed['quote']['prev'], policy_digest=_digest(policy),
                    shadow=projection(account, order, risk['fee']))

    def reconcile(self, file=None, *, report=None):
        s = self.state
        old = s['order']
        if not old:
            raise ValueError('没有影子委托')
        if file is None and report is None and old['status'] in FINAL:
            raise ValueError('委托已结束')
        try:
            if file is None and report is None:
                order = dict(old, status='unknown', updated_at=self.now.isoformat())
            else:
                order = trade_orders.apply_report(old, _load(file) if file else report, self.now)
                if 'prev' in s:
                    prev = s['prev']
                    if any(not (prev*9+5)//10 <= f['price'] <= (prev*11+5)//10 for f in order['fills']):
                        raise ValueError('成交价格越界')
                if s['report_error'] and datetime.fromisoformat(order['asof']) <= datetime.fromisoformat(old['asof']):
                    raise ValueError('需要更新的回读')
            shadow = projection(s['base'], order, s['estimate'])
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            self.record('回报冲突，暂停', report_error=True, plan=None)
            raise ValueError('回报待核') from None
        confirmed = (file is not None or report is not None) and order['status'] != 'unknown'
        if order != old or confirmed and s['report_error']:
            self.record(LABEL[order['status']], order=order, shadow=shadow,
                        report_error=False if confirmed else s['report_error'])

    def match(self, tick=None, *, cancel=False):
        from . import trade_match
        if self.state['report_error']:
            raise ValueError('先解决回报冲突')
        if tick is not None:
            prev = self.state['prev']
            for key in ('bid', 'ask'):
                if tick[key] is not None and not (prev*9+5)//10 <= tick[key] <= (prev*11+5)//10:
                    raise ValueError('盘口价格越界')
            if not cancel and self.state.get('source'):
                from . import trade_cycle
                proof = self.state['source']
                try:
                    account = self.state['account']
                    base = self.state['base']
                    cancel = (self.blockers() != ['影子委托待回读']
                              or trade_cycle._baseline(account) != proof['baseline']
                              or self.state['order']['code'][:2] not in account['permissions']
                              or account['cash'] - account['available'] > base['cash'] - base['available']
                              or any(p['sellable'] < b['sellable'] for p in account['positions']
                                     for b in base['positions'] if p['code'] == b['code'])
                              or _digest(_load(self.root/'policy.json')) != self.state['policy_digest'])
                    if not cancel and proof['side'] == 'buy':
                        rows = trade_cycle._market(proof['day'], proof['version'], self.now)
                        cancel = _digest(rows) != proof['comparison']
                except (ValueError, OSError, KeyError, TypeError, OverflowError):
                    cancel = True
        report = trade_match.match(self.state['order'], tick, self.now, cancel=cancel)
        self.reconcile(report=report)

    def deliver(self, send):
        for seq, kind in list(self.pending.items()):
            if send(seq, kind) is not True:
                break
            self.record('ack', ack=seq)

    def status(self):
        order = self.state['order']
        return dict(mode='offline', blocked=self.blockers(), planned=bool(self.state['plan']),
                    order=order['id'] if order else None, status=order['status'] if order else None,
                    events=self.seq, pending=len(self.pending))


def _decision(journal, args, line=None):
    from . import trade_cycle, trade_notice, trade_readback
    if journal.state['plan']:
        journal.record('旧计划失效', plan=None)
    try:
        if args.cmd == 'manage':
            if args.csv_check:
                journal.sync(trade_readback.CsvAdapter(args.csv_check))
            elif args.gm_check:
                journal.sync(trade_readback.Adapter(args.gm_check))
            elif args.readback:
                journal.sync(broker_account.ReadbackAdapter(args.readback))
        frame = _load(args.file) if line is None else _parse(line)
        if args.cmd == 'manage':
            return trade_cycle.manage(journal, frame, ai=args.ai, submit=args.submit_shadow, sina=args.sina)
        return trade_cycle.cycle(journal, frame, ai=args.ai, submit=args.submit_shadow)
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        if not journal.state['sync_error']:
            journal.record('决策未完成，等待复核', plan=None)
        raise
    finally:
        if args.cmd == 'manage' and args.notify:
            print(json.dumps(trade_notice.dispatch(journal), ensure_ascii=False), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='cmd', required=True)
    for cmd in ('sync', 'readback', 'gm-check', 'csv-check', 'plan', 'reconcile', 'match', 'withdraw'):
        commands.add_parser(cmd).add_argument('file', type=Path)
    for cmd in ('status', 'ready', 'pause', 'resume', 'cancel', 'shadow', 'disconnect', 'inbox', 'notify', 'expire', 'review'):
        commands.add_parser(cmd)
    commands.add_parser('ack').add_argument('sequence',type=int)
    for cmd in ('cycle', 'manage'):
        cycle = commands.add_parser(cmd)
        cycle.add_argument('file', type=Path, help='JSON 文件，manage 可用 - 从管道逐行接收 JSON 帧')
        cycle.add_argument('--ai', action='store_true')
        cycle.add_argument('--submit-shadow', action='store_true')
        if cmd == 'manage':
            source = cycle.add_mutually_exclusive_group()
            for key in ('readback', 'gm-check', 'csv-check'):
                source.add_argument('--' + key, type=Path)
            cycle.add_argument('--notify', action='store_true')
            cycle.add_argument('--sina', action='store_true', help='按输入的公开观察名单向新浪取一次行情和盘口')
    args = parser.parse_args(argv)
    try:
        if args.cmd == 'manage' and args.file == Path('-'):
            if args.ai or sys.stdin.isatty():
                print('连续模式请使用本地行情管道，模型比较请按单帧调用。')
                return 1
            count = 0
            for line in sys.stdin:
                # 等待输入时允许另一进程暂停、确认或重查。每次收到帧后再读取本机时间与事件。
                journal = Journal(paths.DATA / 'trading', datetime.now(BJ))
                message = _decision(journal, args, line)
                count += 1
                print(json.dumps(dict(frame=count, message=message, **journal.status()), ensure_ascii=False), flush=True)
            return 0 if count else 1
        journal = Journal(paths.DATA / 'trading', datetime.now(BJ))
        if args.cmd == 'sync':
            journal.sync(broker_account.ExportFileAdapter(args.file))
        elif args.cmd == 'readback':
            journal.sync(broker_account.ReadbackAdapter(args.file))
        elif args.cmd in ('gm-check', 'csv-check'):
            from . import trade_readback
            adapter = trade_readback.CsvAdapter if args.cmd == 'csv-check' else trade_readback.Adapter
            journal.sync(adapter(args.file))
        elif args.cmd == 'ready':
            from . import trade_cycle
            print(json.dumps(trade_cycle.readiness(journal), ensure_ascii=False))
            return 0
        elif args.cmd in ('cycle', 'manage'):
            print(_decision(journal, args))
        elif args.cmd in ('match', 'withdraw', 'expire'):
            journal.match(None if args.cmd == 'expire' else _load(args.file), cancel=args.cmd == 'withdraw')
        elif args.cmd == 'review':
            from . import trade_review
            print(json.dumps(trade_review.summarize(journal),ensure_ascii=False))
            return 0
        elif args.cmd == 'notify':
            from . import trade_notice
            result = trade_notice.dispatch(journal)
            print(json.dumps(result, ensure_ascii=False))
            return int(result['status'] in ('failed', 'submitted_untracked'))
        elif args.cmd == 'ack':
            if args.sequence not in journal.pending:
                raise ValueError('未找到待确认通知')
            journal.record('ack',ack=args.sequence)
        elif args.cmd == 'plan':
            journal.prepare(args.file)
        elif args.cmd == 'shadow':
            journal.shadow()
        elif args.cmd in ('reconcile', 'disconnect'):
            journal.reconcile(getattr(args, 'file', None))
        elif args.cmd == 'pause':
            journal.record('手动暂停', paused=True, plan=None)
        elif args.cmd == 'resume':
            if any(r != '手动暂停' for r in journal.blockers()):
                raise ValueError('仍有未核项目')
            journal.record('解除手动暂停', paused=False)
        elif args.cmd == 'cancel':
            if not journal.state['plan']:
                raise ValueError('无待撤计划')
            journal.record('撤回影子计划', plan=None)
        elif args.cmd == 'inbox':
            print(json.dumps(journal.pending, ensure_ascii=False))
        print(json.dumps(journal.status(), ensure_ascii=False))
        return 0
    except (ValueError, KeyError, OSError, TypeError, OverflowError):
        print('离线核对未通过，请核对输入文件、审计记录与待回读状态。')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
