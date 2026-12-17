"""计划任务静默启动 run.cmd，等待原脚本结束并传回退出码。"""
import os
from pathlib import Path
import subprocess
import sys


args = sys.argv[1:]
if not args or not all(arg.isascii() and arg.isalpha() for arg in args):
    raise SystemExit(2)

result = subprocess.run(
    [os.environ['ComSpec'], '/d', '/c', r'scripts\run.cmd', *args],
    cwd=Path(__file__).resolve().parents[1],
    creationflags=subprocess.CREATE_NO_WINDOW,
)
raise SystemExit(result.returncode)
