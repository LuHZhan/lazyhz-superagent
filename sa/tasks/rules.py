"""任务视图与任务受理共用的判断规则。"""

import sqlite3


def can_follow_up(row: sqlite3.Row) -> bool:
    """判断已完成的工作任务能否向原 Worker 会话追加指令。

    Args:
        row: 包含任务阶段、分配记录、会话和阻塞信息的查询结果。

    Returns:
        已完成且仍有可用会话、没有待处理问题或运行阻塞时为 True。
    """
    if row["stage"] != "work" or row["status"] != "completed":
        return False
    has_session = bool(row["worker_id"] and row["assignment_id"] and row["session_id"])
    blocked = bool(row["question_id"] or row["run_id"] or row["hold_reason"])
    return has_session and not blocked


def check_block_reason(in_scope: bool, closed: bool, initial: bool = False) -> str | None:
    """根据工单状态判断阻塞原因，同时关闭和转出时优先提示已关闭。

    Args:
        in_scope: 工单处理人是否还在受理范围内。
        closed: 工单是否已关闭。
        initial: 是否为首次受理前的判断，决定关闭原因的提示文案。

    Returns:
        阻塞原因，仍可处理时为 None。
    """
    if closed:
        return "受理前 BUG 已关闭" if initial else "BUG 已关闭，任务已保留"
    if not in_scope:
        return "处理人已转出范围，等待本人决定"
    return None
