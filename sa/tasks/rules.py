"""任务视图与任务受理共用的判断规则。"""

import sqlite3


def can_follow_up(row: sqlite3.Row) -> bool:
    return bool(row["stage"] == "work" and row["status"] == "completed" and row["worker_id"]
                and row["assignment_id"] and row["session_id"] and not row["question_id"]
                and not row["run_id"] and not row["hold_reason"])


def check_block_reason(in_scope: bool, closed: bool, initial: bool = False) -> str | None:
    """根据工单状态判断阻塞原因，同时关闭和转出时优先提示已关闭。"""
    if closed:
        return "受理前 BUG 已关闭" if initial else "BUG 已关闭，任务已保留"
    if not in_scope:
        return "处理人已转出范围，等待本人决定"
    return None
