"""项目 AI 分析。仅从后端连接指定中转，密钥由运行账户在项目外单独设置。"""
import argparse
from datetime import date
import getpass
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import warnings


PROFILE = (Path(os.environ['LOCALAPPDATA'])/'AI-UMA' if os.name == 'nt'
           else Path.home()/'.config'/'ai-uma')/'relay.json'


def settings(*, reviewer=None, scout=False):
    if not PROFILE.is_file():
        raise ValueError(f'请配置 AI 中转参数：{PROFILE}')
    data = json.loads(PROFILE.read_text(encoding='utf-8-sig'))
    # 普通问答、逐股授权和统一决策各自按原入口选择模型。
    assignments = data.pop('review_models', {}) if isinstance(data, dict) else {}
    if (not isinstance(data,dict) or set(data) != {'relay','requested_group','model','reasoning_effort'}
            or not all(isinstance(v,str) and v.strip() for v in data.values())
            or not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+',data['relay'])
            or data['reasoning_effort'] not in ('low','medium','high','xhigh','max')):
        raise ValueError('AI 中转参数无效，请检查 relay.json')
    if reviewer is not None:
        from .lab.review import ROLES
        decision = PROFILE.with_name('decision.json')
        if not scout and decision.is_file():
            from . import decision_relay
            return decision_relay.policy(decision, data['relay'], reviewer)
        if scout:
            from . import paths
            policy = json.loads((paths.HOME/'scout-approvals/market.json').read_bytes())
            if policy['relay'] != data['relay'] or policy['group'] != data['requested_group']:
                raise ValueError('独立研究未授权该中转或分组')
            assignments = policy['models']
            if reviewer not in assignments:
                raise ValueError('独立研究未授权该角色')
        if (reviewer not in ROLES or not isinstance(assignments, dict) or assignments.keys() - ROLES.keys()
                or not all(isinstance(v, str) and v.strip() and v == v.strip() for v in assignments.values())):
            raise ValueError('盲评模型分配无效，请检查 relay.json 的 review_models')
        data['model'] = assignments.get(reviewer, data['model'])
    return data


def _key_file(config):
    # 更换中转域名后须单独设置密钥，避免向新服务发送旧凭据。
    name = config['relay']
    if config.get('decision'):
        name += '.decision.' + config['model']
    return PROFILE.with_name(name + ('.dpapi' if os.name == 'nt' else '.key'))


def _dpapi(data, *, protect):
    import ctypes as ct
    from ctypes import wintypes

    class Blob(ct.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ct.c_void_p)]

    source = ct.create_string_buffer(data)
    raw = Blob(len(data), ct.addressof(source))
    result = Blob()
    crypt = ct.windll.crypt32
    convert = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    if not convert(ct.byref(raw), None, None, None, None, 1, ct.byref(result)):
        raise ValueError('Windows 无法处理凭据，请用运行任务的账户重新设置')
    try:
        return ct.string_at(result.data, result.size)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(result.data))


def _validate(key):
    if not key or not key.isascii() or not key.isprintable() or ' ' in key:
        raise ValueError('AI 密钥为空或格式错误')
    return key


def _save(key, config):
    _validate(key)
    path = _key_file(config)
    data = key.encode('ascii')
    if os.name == 'nt':
        data = _dpapi(data, protect=True)
    f = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with f:
            f.write(data)
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def _key(config):
    path = _key_file(config)
    if not path.is_file():
        if config.get('decision'):
            raise ValueError('缺少统一决策模型的独立凭据')
        raise ValueError(f"请先用 python -m ashare.ai_relay setup 设置 {config['requested_group']} 密钥")
    if os.name != 'nt' and path.stat().st_mode & 0o077:
        raise ValueError('AI 密钥文件只允许运行账户访问，请设置权限 600')
    data = path.read_bytes()
    if os.name == 'nt':
        data = _dpapi(data, protect=False)
    return _validate(data.decode('ascii'))


def ask(instruction, packet, *, timeout=240):
    return _ask(instruction, packet, timeout=timeout)


def ask_decision(reviewer, instruction, packet, *, receipt, timeout=240):
    """统一决策只使用独立配置，缺少配置时禁止借用默认分组。"""
    from . import decision_relay
    return decision_relay.ask(reviewer, instruction, packet, receipt, timeout)


def _ask(instruction, packet, *, timeout, reviewer=None, receipt=None, config=None):
    from . import paths
    if not paths.enabled('relay'):
        raise ValueError('独立目录未启用外部模型')
    if config is None:
        if reviewer and receipt and receipt.get('scope') == 'scout':
            config = settings(reviewer=reviewer, scout=True)
        else:
            config = settings(reviewer=reviewer) if reviewer else settings()
    if receipt is not None and config['model'] != receipt['model']:
        raise ValueError('模型配置变化')
    key = _key(config)
    from . import decision_relay
    route, payload, headers = decision_relay.request(config, key, instruction, packet)
    conn = http.client.HTTPSConnection(config['relay'], timeout=timeout)
    try:
        conn.request('POST', route, payload, headers)
        reply = conn.getresponse()
        if reply.status != 200:
            raise ValueError(f'AI 中转 HTTP {reply.status}，请核对密钥、分组和用量')
        raw = reply.read()
        if receipt is not None:
            # YS 可返回多条同名请求头。分别留摘要供服务端对账，不能代替模型身份和上下文。
            receipt['trace'] = dict(request_sha256=sha256(payload).hexdigest(),
                                    response_sha256=sha256(raw).hexdigest(),
                                    request_ids=[sha256(value.strip().encode()).hexdigest()
                                                 for name, value in reply.getheaders()
                                                 if name.lower() == 'x-request-id' and value.strip()])
    except (OSError, http.client.HTTPException):
        raise ValueError('AI 中转连接失败或超时') from None
    finally:
        conn.close()
    try:
        result = json.loads(raw)
        if receipt is not None:
            from .review_receipts import record_response
            record_response(receipt, result, secret=key)
        content = decision_relay.extract(result, route, config['model'])
        answer = json.loads(content)
    except (json.JSONDecodeError, UnicodeError, KeyError, IndexError, TypeError):
        raise ValueError('AI 中转未返回有效的 JSON 答复') from None
    if not isinstance(answer, (dict, list)) or key in content:
        raise ValueError('AI 答复不可用')
    return answer


def review_close(through):
    """只对照原次交易日，不用更晚批次顶替；不再次调用模型。"""
    from . import automation, exchange_calendar, paper, paths

    root = paths.DATA/'ai-runs'
    lines = []
    for file in sorted(root.glob('????-??-??/close-*.json')):
        day = file.parent.name
        if day >= through:
            continue
        record = paper._read(file)
        if not record['prospective']:
            continue
        target = exchange_calendar.next_session(date.fromisoformat(day))
        if not target or str(target) > through:
            continue
        target = str(target)
        proof = file.with_suffix('.review')
        if not proof.exists():
            if not automation._ready(target):
                lines.append(f'{day} → {target} 缺次日收盘')
                continue
            actual = automation._read(paths.day_dir(target)/'summary.json')
            if any(type(actual.get(k)) is not int for k in ('up','down')):
                lines.append(f'{day} → {target} 涨跌家数待核')
                continue
            spread = actual['up'] - actual['down']
            rule = record['answer']['invalidate']
            hit = spread < rule['value'] if rule['op'] == '<' else spread > rule['value']
            paper._write(proof, dict(source=paper._digest(file), target=target, up=actual['up'], down=actual['down'],
                                     spread=spread, invalidated=hit, at=paper._now().isoformat()), exclusive=True)
        result = paper._read(proof)
        if result['source'] != paper._digest(file) or result['target'] != target:
            raise ValueError('收盘分析与复核原件不符')
        lines.append(f"{day} → {target} 涨跌家数差 {result['spread']}，{'触发失效' if result['invalidated'] else '未触发'}")
    return lines


def scheduled_close(day):
    """两次收评共用当日事前记录；隔离恢复和显式本机推理不外发。"""
    from . import automation, paper, paths

    if not paths.enabled('relay') or (paths.HOME/'inference.json').is_file():
        return '隔离或本机模式，未调用中转'
    if not PROFILE.is_file() or not _key_file(settings()).is_file():
        return '中转参数或密钥未就绪，未调用'
    for file in sorted((paths.DATA/'ai-runs'/day).glob('close-*.json'), reverse=True):
        record = paper._read(file)
        if record['packet']['date'] == day and record['answer']['date'] == day:
            if record['packet']['facts'] == automation._text(day, 'close'):
                return '已有同批收盘分析'
            break
    return _close(day)


def _close(day=None):
    from . import automation, exchange_calendar, paper, paths

    scheduled = day is not None
    if not scheduled:
        day = max((p.parent.name for p in paths.DAILY.glob('????-??-??/published.txt')), default='')
    text = automation._text(day, 'close') if day else ''
    if not text:
        raise ValueError('缺可核对的最新收盘批次')
    if not scheduled:
        print(f'{day} 沪深主板 · {text}')
    packet = {'date':day, 'facts':text}
    instruction = ('只描述盘面，不预测，不给买卖建议。缺数不能按零处理。返回对象，含 date 原日期、'
                   'summary 盘面特征、counter 反面证据或局限、verify 后续核对点，后三项各用一句中文。'
                   'invalidate 为次交易日上涨家数减下跌家数的失效条件对象，op 为 < 或 >，value 填整数，须与 verify 一致。')
    config = settings()
    result = ask(instruction, packet)
    fields = {'summary':'盘面', 'counter':'局限', 'verify':'待核'}
    if (not isinstance(result, dict) or result.get('date') != day or
            not all(isinstance(result.get(k),str) and result[k].strip() for k in fields)):
        raise ValueError('AI 收盘分析错日或缺项')
    rule = result.get('invalidate')
    if not isinstance(rule,dict) or rule.get('op') not in ('<','>') or type(rule.get('value')) is not int:
        raise ValueError('缺收盘分析失效条件')
    now = paper._now()
    prospective = (day == str(now.date()) and '15:00' <= now.strftime('%H:%M') < '21:38'
                   and exchange_calendar.is_session(now.date()) is True)
    file = paths.DATA/'ai-runs'/day/f'close-{now:%Y%m%d-%H%M%S-%f}.json'
    paper._write(file, dict(at=now.isoformat(), prospective=prospective, config=config, packet=packet,
                            instruction=instruction, answer=result), exclusive=True)
    status = f"{'事前记录' if prospective else '仅回顾'} · {file.name}"
    if scheduled:
        return status
    print(status)
    for k, title in fields.items():
        print(f'{title}：{result[k]}')


def check_sample():
    result = ask('这是虚构样本。仅返回对象，more 填家数较多的一方：上涨或下跌。',
                 {'上涨':2,'下跌':1}, timeout=60)
    if result != {'more':'上涨'}:
        raise ValueError('AI 样本核对未通过')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['setup', 'check', 'close', 'review'])
    mode = parser.parse_args().mode
    if mode == 'review':
        from . import paper
        print('\n'.join(review_close(str(paper._now().date()))) or '暂无到期的事前收盘分析')
        return
    config = settings()
    print('https://{relay}/v1 · 目标分组 {requested_group} · {model} · {reasoning_effort}'.format(**config))
    if mode == 'close':
        return _close()
    if mode == 'setup':
        if not sys.stdin.isatty():
            raise ValueError('请在本机交互终端输入密钥')
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            key = getpass.getpass('请粘贴上述分组的密钥（输入隐藏，回车保存或替换）：').strip()
        _save(key, config)
        if _key(config) != key:
            raise ValueError('密钥保存后回读不一致')
        print('密钥已保存。正在用虚构样本验证，连接失败也会保留密钥。', flush=True)
    check_sample()
    print('虚构样本推理通过。实际计费分组请在中转站用量记录核对。')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, EOFError, getpass.GetPassWarning) as exc:
        sys.exit(str(exc))
