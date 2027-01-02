"""测试程序与宿主之间的标准输入输出协议。"""

import json
import sys


def request(method: str, *args: object) -> object:
    """发送一次请求，等待宿主验证权限并返回结果。"""
    print(json.dumps([method, *args], allow_nan=False), file=sys.__stdout__, flush=True)
    return json.loads(sys.__stdin__.readline())
