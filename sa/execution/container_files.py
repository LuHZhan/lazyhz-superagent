"""宿主机只读取容器脚本源码，通过隔离解释器执行，参数单独从 stdin 传递。"""

from pathlib import Path

FILE_PROGRAM = Path(__file__).with_name("container_program.py").read_text(encoding="utf-8")
