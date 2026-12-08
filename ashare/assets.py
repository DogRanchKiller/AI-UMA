"""读取要内联到单文件页面的 UTF-8 样式和脚本。"""
from functools import cache
from pathlib import Path

DIR = Path(__file__).with_name('assets')


@cache
def text(name: str) -> str:
    source = (DIR / name).read_text(encoding='utf-8')
    if source.startswith('\ufeff'):
        raise ValueError(f'{name} 带 BOM')
    return source
