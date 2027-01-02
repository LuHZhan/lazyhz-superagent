"""验收程序仅能上报观察值，无法直接修改任务结果。"""

from ._rpc import request


def check(criterion_id: str, passed: bool | None, observation: str) -> None:
    """逐条记录比较结果与观测值。无法确定时传 None。"""
    request("check", criterion_id, passed, observation)
