"""Windows 本机识别。只生成待核字段，没有账本入口。"""
import io
import json
from pathlib import Path
import re
import subprocess
import unicodedata
import wave


SCRIPT = Path(__file__).resolve().parents[1]/'scripts/wealth_media.ps1'
MAX_UPLOAD = 8 * 1024 * 1024


def candidate(text, *, voice=False):
    s = ''.join(unicodedata.normalize('NFKC', text or '').split()).translate(
        str.maketrans('零一二三四五六七八九幺点·', '01234567891..'))
    s = s.replace(':', '').replace('成交价款', '金额').replace('成交均价', '成交价格')
    if s.count('代码') > 1 or s.count('买入')+s.count('卖出') > 1:
        return dict.fromkeys(('code','side','price','qty'), '')
    # 中文 OCR 可能按列输出。只接受字段顺序和委托、成交分列均明确的表格。
    columns = re.search(r'证券代码交易方向委托数量成交价格成交数量\D*(\d{6})(买入|卖出)', s)
    if columns:
        lines = [''.join(line.split()) for line in (text or '').splitlines()]
        i = next((i for i, line in enumerate(lines) if line in ('买入', '卖出')), len(lines))
        if len(lines) > i+3 and lines[i+1].isdigit():
            return candidate(f'代码{columns[1]}{columns[2]}价格{lines[i+2]}成交{lines[i+3]}股', voice=voice)
        s = ''
    fields = {}
    for key, pattern in [('code', r'代码(\d{6})(?!\d)'), ('side', r'(买入|卖出)'),
                         ('price', r'(?:成交价格?|(?<!委托)价格)(\d+\.\d{2})(?![.\d])'),
                         ('qty', r'成交(?:数量|股数|量)?([1-9]\d*)(?![.\d])')]:
        matches = re.findall(pattern, s)
        fields[key] = matches[0] if len(matches) == 1 else ''
    if voice:
        # R02 的高置信度转写也有小数末位错误，价格留给用户对照原始成交回报填写。
        fields['price'] = ''
    return fields


def upload(mime, raw):
    if mime == 'audio/wav':
        try:
            with wave.open(io.BytesIO(raw)) as audio:
                if (audio.getnchannels()!=1 or audio.getsampwidth()!=2 or not 8000<=audio.getframerate()<=48000
                        or not 0<audio.getnframes()<=30*audio.getframerate()
                        or len(audio.readframes(audio.getnframes()))!=2*audio.getnframes()):
                    raise ValueError
        except (wave.Error, EOFError) as exc:
            raise ValueError from exc
        kind = 'voice'
    elif ((mime=='image/png' and raw.startswith(b'\x89PNG\r\n\x1a\n')) or
          (mime=='image/jpeg' and raw.startswith(b'\xff\xd8\xff'))):
        kind = 'image'
    else:
        raise ValueError
    try:
        result = subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-File',SCRIPT,'-Kind',kind],
                                input=raw, capture_output=True, check=True, timeout=25)
        fields = candidate(json.loads(result.stdout)['text'], voice=kind=='voice')
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        return dict(error='本机识别失败，请检查文件和中文识别组件，或手动填写。')
    if not any(fields.values()):
        return dict(error='未识别出单笔成交。请裁剪到一笔或按示例重录，也可手填。')
    return dict(fields=fields)


def recognize(folder):
    result = subprocess.run(['powershell.exe', '-NoProfile', '-File', SCRIPT, Path(folder).resolve()],
                            capture_output=True, check=True, timeout=120)
    for line in result.stdout.splitlines():
        row = json.loads(line)
        voice = Path(row['file']).suffix.lower() == '.wav'
        yield dict(file=row['file'], fields=candidate(row['text'], voice=voice), confidence=row['confidence'],
                   unavailable=bool(row['error'] or not row['text']))
