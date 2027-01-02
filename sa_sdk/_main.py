"""容器内部的单次测试入口。宿主不会导入或执行测试代码。"""

import io
import json
import runpy
import sys
import traceback
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from ._rpc import request


def main() -> None:
    """截取调试文本，异常时保留非零退出码。"""
    if Path(__file__).resolve() != Path("/workspace/sa_sdk/_main.py"):
        raise RuntimeError("测试入口仅用于 SA 的隔离容器")
    source = json.loads(sys.stdin.readline())
    script = Path("/tmp/test.py")
    with script.open("x", encoding="utf8") as file:
        file.write(source)
    log = io.StringIO()
    try:
        with redirect_stdout(log), redirect_stderr(log):
            runpy.run_path(str(script), run_name="__main__")
    except BaseException as error:
        traceback.print_exc(file=log, limit=5)
        request("log", log.getvalue()[-4000:])
        raise RuntimeError("沙箱程序退出") from error
    request("log", log.getvalue()[-4000:])


if __name__ == "__main__":
    main()
