"""本机只读核对模拟交单。CLI 只输出 Camber 需要唤醒的账户。"""
from datetime import date, datetime

from . import exchange_calendar


_NO_PACK = '未找到当日资料包，尚未交单'
_NO_ORDER = '已封包，尚未交单'


def order_status(day, account):
    from . import paper, paths

    with paper._account_dir(account):
        folder = paths.PAPER / 'inputs' / day
        orders = paths.PAPER / 'orders'
        target = orders / f'{day}.json'
        # paper._write 在同目录写临时文件，再用 os.link 独占创建订单。先看临时文件，
        # 再查目标，避免把刚完成链接、已清走临时文件的订单当成缺单。
        writing = orders.exists() and any(p.name.startswith('tmp') for p in orders.iterdir())
        if target.exists() or target.is_symlink():
            try:
                record = paper._read(target)
                draft = record['order']
                received = datetime.fromisoformat(record['received_at'])
                if (draft['signal_day'] != day or received.date().isoformat() != day
                        or received.hour != 18 or not record['inputs_sha256']):
                    return '订单异常，信号日、收单时间或资料包摘要不符'
                state, _ = paper._sealed(day, record['inputs_sha256'])
                errors = paper._validate(draft, state)
                if account == 'A2':
                    errors.extend(paper._validate_a2(draft, state, paper._ladder(folder)))
                return '订单异常，' + errors[0] if errors else ''
            except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
                return '订单异常，无法核实收单记录或封存资料'
        if writing:
            return '订单目录有写入临时文件，交单待核'
        if target.with_suffix('.receipt.json').exists():
            return '订单异常，有回执但缺订单文件'
        if not folder.exists():
            return _NO_PACK
        try:
            paper._sealed(day)
        except (OSError, ValueError, KeyError, TypeError):
            return '已封包但资料包异常，尚未交单' if (folder/'manifest.json').is_file() else '资料包异常，缺少封包摘要'
        return _NO_ORDER


def _checks(day, accounts):
    from . import automation, paper

    starts = {'A1': paper.START, 'A2': paper.A2_START}
    active = [a for a in accounts if day >= starts[a]]
    session = exchange_calendar.is_session(date.fromisoformat(day))
    if session is False or not active:
        return {}
    if session is None:
        return {a: '交易日历待更新，无法确认开市' for a in active}
    if not automation._ready(day):
        return {a: '当日复盘未发布或快照未核实' for a in active}
    return {a: order_status(day, a) for a in active}


def paper_issues(day: str, accounts: tuple[str, ...]) -> list[str]:
    """供定时核对指定账户。休市、尚未启用和已交有效单的账户不报缺。"""
    try:
        checks = _checks(day, accounts)
    except OSError:
        return [f'{"、".join(accounts)} 模拟单：无法读取本地发布或交单记录，待核']
    return [f'{account} 模拟单：{issue}' for account, issue in checks.items() if issue]


def _due():
    from . import paper

    now = paper._now()
    if now.hour != 18 or not 45 <= now.minute < 55:
        return 'NONE'
    statuses = _checks(now.date().isoformat(), ('A1', 'A2'))
    due = [a for a, status in statuses.items() if status in (_NO_PACK, _NO_ORDER)]
    if not due or paper._now() >= now.replace(minute=55, second=0, microsecond=0):
        return 'NONE'
    return 'BOTH' if len(due) == 2 else due[0]


def main():
    try:
        result = _due()
    except Exception:
        # 自动任务只识别这四个值，读取失败不能当成缺单。
        result = 'NONE'
    print(result)


if __name__ == '__main__':
    main()
