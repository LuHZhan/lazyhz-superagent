"""任务数据的读写，事务由调用方管理。"""

import sqlite3
from collections.abc import Iterator

from ..routing.router import RoutingCandidate
from ..sources.trigger import Trigger


class TaskDAO:
    @staticmethod
    def get_by_id(db: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
        return db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()

    @staticmethod
    def list_all(db: sqlite3.Connection) -> Iterator[sqlite3.Row]:
        yield from db.execute("SELECT * FROM tasks ORDER BY rowid")

    @staticmethod
    def list_aliases(db: sqlite3.Connection, task_id: str) -> list[str]:
        rows = db.execute("SELECT draft_id FROM task_aliases WHERE task_id=? ORDER BY rowid", (task_id,))
        return [row["draft_id"] for row in rows]

    @staticmethod
    def hold_by_issue(db: sqlite3.Connection, source_instance: str, issue: str, reason: str) -> None:
        """暂停未完成任务，跳过已忽略的工单，投递结果未知时只保存暂停原因。

        Args:
            db: 当前事务。
            source_instance: 工单所属信源。
            issue: 该信源中的工单编号。
            reason: 阻塞继续处理的原因。
        """
        db.execute(
            """UPDATE tasks SET hold_reason=?,
                   status=CASE WHEN status='uncertain' THEN status ELSE 'paused' END,
                   error=CASE WHEN status='uncertain' THEN error ELSE ? END
                   WHERE source_instance=? AND issue=? AND stage!='skipped'
                   AND status IN ('queued','running','waiting','failed','uncertain','paused')""",
            (reason, reason, source_instance, issue),
        )

    @staticmethod
    def create(
        db: sqlite3.Connection,
        task_id: str,
        trigger: Trigger,
        *,
        worker_type_id: str,
        worker_type_name: str,
        worker_config_id: str,
        stage: str,
        status: str,
        error: str | None,
    ) -> None:
        db.execute(
            """INSERT INTO tasks(id,source,source_instance,issue,title,instruction,description,
                   stage,status,error,workspace_kind,merge_mode,worker_type_id,worker_type_name,worker_config_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                task_id,
                trigger.source,
                trigger.source_instance,
                trigger.issue,
                trigger.title,
                trigger.content,
                trigger.description,
                stage,
                status,
                error,
                trigger.workspace_kind,
                trigger.merge_mode,
                worker_type_id,
                worker_type_name,
                worker_config_id,
            ),
        )

    @staticmethod
    def requeue(db: sqlite3.Connection, task_id: str) -> None:
        db.execute("UPDATE tasks SET status='queued',error=NULL WHERE id=?", (task_id,))

    @staticmethod
    def apply_reply(db: sqlite3.Connection, task_id: str, stage: str) -> None:
        """清除已答复的问题，保留已有暂停和对应原因。

        Args:
            db: 当前事务。
            task_id: 任务编号。
            stage: 根据问题类型选择的下一处理阶段。
        """
        db.execute(
            """UPDATE tasks SET question_id=NULL,stage=?,
                   status=CASE WHEN status='paused' THEN 'paused' ELSE 'queued' END,
                   error=CASE WHEN status='paused' THEN error END WHERE id=?""",
            (stage, task_id),
        )

    @staticmethod
    def get_next_routing_id(db: sqlite3.Connection) -> str | None:
        """查询下一项待分派任务的 ID。

        Args:
            db: 当前事务的数据库连接。

        Returns:
            待分派任务中最近一次事件最早入库的任务 ID，队列为空时返回 None。
        """
        row = db.execute("""SELECT t.id FROM tasks t WHERE t.stage='route' AND t.status='queued'
                          ORDER BY (SELECT max(rowid) FROM events WHERE task_id=t.id) LIMIT 1""").fetchone()
        return row["id"] if row else None

    @staticmethod
    def list_routing_candidates(
        db: sqlite3.Connection,
        task_id: str,
        trigger: Trigger,
    ) -> list[RoutingCandidate]:
        """筛选同一线程内可接收输入的其他任务。

        Args:
            db: 当前路由事务。
            task_id: 本轮分派的草稿，不能作为自己的候选项。
            trigger: 提供信源线程和可选工作区约束的输入。

        Returns:
            仅含路由所需字段的任务摘要。
        """
        rows = db.execute(
            """SELECT t.id,t.title,t.status,t.instruction
                          FROM tasks t JOIN threads h ON t.id=h.task_id WHERE h.source_instance=?
                          AND h.thread_id=? AND t.id!=?
                          AND (? IS NULL OR (t.workspace_kind=? AND t.merge_mode=?))
                          AND (t.worker_id IS NOT NULL OR
                          (t.status='paused' AND t.stage IN ('clarify','route')))""",
            (
                trigger.source_instance,
                trigger.thread_id,
                task_id,
                trigger.workspace_kind,
                trigger.workspace_kind,
                trigger.merge_mode,
            ),
        )
        return [
            RoutingCandidate(id=row["id"], title=row["title"], status=row["status"], instruction=row["instruction"])
            for row in rows
        ]

    @staticmethod
    def mark_routing_failed(db: sqlite3.Connection, task_id: str, error: str) -> None:
        db.execute(
            """UPDATE tasks SET status='failed',error=? WHERE id=? AND stage='route'
                   AND status='queued'""",
            (error, task_id),
        )

    @staticmethod
    def wait_for_clarification(db: sqlite3.Connection, task_id: str, question_id: str) -> None:
        db.execute("UPDATE tasks SET stage='clarify',status='waiting',question_id=? WHERE id=?", (question_id, task_id))

    @staticmethod
    def assign_worker(db: sqlite3.Connection, task_id: str, worker_id: str, assignment_id: str) -> None:
        db.execute(
            "UPDATE tasks SET worker_id=?,assignment_id=?,stage='work' WHERE id=?", (worker_id, assignment_id, task_id)
        )

    @staticmethod
    def replace_draft_with_alias(db: sqlite3.Connection, draft: str, target: str) -> None:
        """关联记录迁走后，重定向草稿的历史别名并删除草稿任务。

        Args:
            db: 合并任务的事务。
            draft: 将转为别名的草稿任务。
            target: 实际接收关联记录的任务。
        """
        db.execute("UPDATE task_aliases SET task_id=? WHERE task_id=?", (target, draft))
        db.execute("INSERT INTO task_aliases(draft_id,task_id) VALUES (?,?)", (draft, target))
        db.execute("DELETE FROM tasks WHERE id=?", (draft,))

    @staticmethod
    def clear_hold(db: sqlite3.Connection, task_id: str) -> None:
        db.execute("UPDATE tasks SET hold_reason=NULL WHERE id=?", (task_id,))

    @staticmethod
    def wait_for_repository_decision(db: sqlite3.Connection, task_id: str, question_id: str) -> None:
        db.execute("UPDATE tasks SET status='waiting',question_id=?,error=NULL WHERE id=?", (question_id, task_id))

    @staticmethod
    def requeue_after_merge(db: sqlite3.Connection, task_id: str) -> None:
        db.execute(
            """UPDATE tasks SET status='queued',stage=CASE WHEN worker_id IS NULL THEN 'route' ELSE stage END,
                   error=NULL,question_id=NULL WHERE id=? AND status IN ('completed','paused','failed','waiting')""",
            (task_id,),
        )

    @staticmethod
    def start_run(db: sqlite3.Connection, task_id: str, run_id: str) -> None:
        db.execute("UPDATE tasks SET status='running',run_id=? WHERE id=?", (run_id, task_id))

    @staticmethod
    def save_session(db: sqlite3.Connection, task_id: str, session_id: str) -> None:
        db.execute("UPDATE tasks SET session_id=? WHERE id=?", (session_id, task_id))

    @staticmethod
    def get_run_delivery(db: sqlite3.Connection, task_id: str, run_id: str) -> sqlite3.Row | None:
        """按运行标识核对当前任务和原事件的原生回执。

        Args:
            db: 当前事务。
            task_id: 任务编号。
            run_id: 本次运行标识。

        Returns:
            任务现状和原生会话、回合编号，没有该运行记录时为 None。
        """
        return db.execute(
            """SELECT t.status,t.run_id,e.native_session,e.native_turn FROM tasks t
                           JOIN events e ON t.id=e.task_id WHERE t.id=? AND e.run_id=?""",
            (task_id, run_id),
        ).fetchone()

    @staticmethod
    def release_run(db: sqlite3.Connection, task_id: str) -> None:
        db.execute("UPDATE tasks SET run_id=NULL WHERE id=?", (task_id,))

    @staticmethod
    def end_run(db: sqlite3.Connection, task_id: str, *, status: str, error: str | None = None) -> None:
        """释放运行占用并保留已有问题，调用方负责确认运行归属。

        Args:
            db: 当前事务。
            task_id: 任务编号。
            status: 本次执行结束后的任务状态。
            error: 保存的错误或暂停原因，未提供时清空。
        """
        db.execute("UPDATE tasks SET status=?,error=?,run_id=NULL WHERE id=?", (status, error, task_id))

    @staticmethod
    def end_run_if_current(db: sqlite3.Connection, task_id: str, run_id: str, *, status: str, error: str) -> None:
        """只允许仍持有任务的运行写入错误，防止迟到回执覆盖新状态。

        Args:
            db: 当前事务。
            task_id: 任务编号。
            run_id: 本次运行标识。
            status: 结束后的任务状态。
            error: 本次运行失败原因。
        """
        db.execute(
            "UPDATE tasks SET status=?,error=?,run_id=NULL WHERE id=? AND run_id=?", (status, error, task_id, run_id)
        )

    @staticmethod
    def apply_run_result(
        db: sqlite3.Connection, task_id: str, *, status: str, question_id: str | None, error: str | None = None
    ) -> None:
        """写入执行结果、释放运行占用并更新待答问题。

        Args:
            db: 当前事务。
            task_id: 任务编号。
            status: 执行后的任务状态。
            question_id: 新问题的消息编号，传入 None 会清除旧问题。
            error: 当前暂停或失败原因，没有时清空。
        """
        db.execute(
            "UPDATE tasks SET status=?,error=?,question_id=?,run_id=NULL WHERE id=?",
            (status, error, question_id, task_id),
        )

    @staticmethod
    def queue_workspace_input(db: sqlite3.Connection, task_id: str) -> None:
        """切回工作阶段并释放运行占用，已有暂停原因时继续暂停。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
        """
        db.execute(
            """UPDATE tasks SET status=CASE WHEN hold_reason IS NULL THEN 'queued' ELSE 'paused' END,
                   stage='work',question_id=NULL,run_id=NULL,error=hold_reason WHERE id=?""",
            (task_id,),
        )

    @staticmethod
    def resume_waiting(db: sqlite3.Connection, task_id: str, question_id: str) -> None:
        """重复申请时继续等待原问题，保留已有错误。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            question_id: 问题消息 ID。
        """
        db.execute("UPDATE tasks SET status='waiting',question_id=?,run_id=NULL WHERE id=?", (question_id, task_id))

    @staticmethod
    def defer_preparation(db: sqlite3.Connection, task_id: str) -> None:
        """释放工作区准备占用，仅将运行中的任务重新排队。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
        """
        db.execute(
            """UPDATE tasks SET run_id=NULL,
                   status=CASE WHEN status='running' THEN 'queued' ELSE status END WHERE id=?""",
            (task_id,),
        )

    @staticmethod
    def fail_preparation(db: sqlite3.Connection, task_id: str, run_id: str, error: str) -> None:
        """仅记录当前运行的准备失败，保留暂停原因。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            run_id: 本次运行 ID。
            error: 失败原因。
        """
        db.execute(
            """UPDATE tasks SET status=CASE WHEN hold_reason IS NULL THEN 'failed' ELSE 'paused' END,
                   error=COALESCE(hold_reason,?),run_id=NULL WHERE id=? AND run_id=?""",
            (error, task_id, run_id),
        )

    @staticmethod
    def list_issue_ids(db: sqlite3.Connection, source_instance: str, issue: str) -> list[str]:
        """查询指定信源工单关联的全部任务 ID。

        Args:
            db: 当前事务的连接。
            source_instance: 信源实例标识。
            issue: 工单编号。

        Returns:
            该工单关联的任务 ID 列表。
        """
        rows = db.execute("SELECT id FROM tasks WHERE source_instance=? AND issue=?", (source_instance, issue))
        return [row["id"] for row in rows]

    @staticmethod
    def get_canonical_id(db: sqlite3.Connection, task_id: str) -> str | None:
        """解析合并前的草稿别名并核对目标任务是否存在。

        Args:
            db: 当前事务的连接。
            task_id: 原任务或合并前的草稿 ID。

        Returns:
            当前任务 ID，找不到时为 None。
        """
        row = db.execute(
            """SELECT id FROM tasks WHERE id=COALESCE(
                         (SELECT task_id FROM task_aliases WHERE draft_id=?), ?)""",
            (task_id, task_id),
        ).fetchone()
        return row["id"] if row else None
