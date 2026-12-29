"""路由与执行后端共用的异常，调用方根据失败范围决定是否继续。"""


class BackendError(RuntimeError):
    """请求未投递或后端明确返回失败，区别于投递结果未知。"""


class FatalToolError(BackendError):
    """宿主机操作失败，必须终止当前 Worker 回合。"""
