"""信源事件的监听、去重、合并和投递状态读写。"""

import json
import sqlite3
import time
from dataclasses import asdict
from typing import Literal

from ..sources.trigger import IssueLabel, Trigger
from .delivery_dao import DeliveryDAO

DeliveryState = Literal["ready", "running", "uncertain", "done", "superseded"]


class EventDAO:
    @staticmethod
    def ensure_listening_since(db: sqlite3.Connection, source_instance: str) -> float:
        """获取信源的监听起点，首次监听时记录当前时间。

        Args:
            db: 当前事务的数据库连接。
            source_instance: 信源实例标识。

        Returns:
            该信源首次开始监听的 Unix 时间戳，单位为秒。
        """
        db.execute("INSERT OR IGNORE INTO listeners VALUES (?,?)", (source_instance, time.time()))
        return db.execute("SELECT since FROM listeners WHERE source_instance=?", (source_instance,)).fetchone()[0]

    @staticmethod
    def find_recorded_ids(db: sqlite3.Connection, source_instance: str, event_ids: list[str]) -> set[str]:
        """按信源分批查询已经处理过的事件。

        Args:
            db: 当前事务的连接。
            source_instance: 事件所属信源实例。
            event_ids: 待核对的事件编号。

        Returns:
            已存在的编号集合。
        """
        recorded = set()
        for start in range(0, len(event_ids), 500):
            batch = event_ids[start : start + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = db.execute(
                f"SELECT event_id FROM events WHERE source_instance=? AND event_id IN ({placeholders})",
                (source_instance, *batch),
            )
            recorded.update(row["event_id"] for row in rows)
        return recorded

    @staticmethod
    def get_uncertain_delivery(db: sqlite3.Connection, task_id: str, session_id: str | None) -> sqlite3.Row | None:
        """查找可从原生历史或本地回执核对的未知投递。

        Args:
            db: 当前事务的连接。
            task_id: 所属任务。
            session_id: 任务当前绑定的后端会话。

        Returns:
            原运行、会话与回合标识，未找到或回执缺失时为 None。
        """
        event = db.execute(
            """SELECT run_id,native_session,native_turn FROM events
                           WHERE task_id=? AND state='uncertain' AND run_id IS NOT NULL
                           AND native_session=? LIMIT 1""",
            (task_id, session_id),
        ).fetchone()
        if not event or event["native_turn"] is not None:
            return event
        if DeliveryDAO.get_completed(db, task_id, event["run_id"], event["native_session"], None):
            return event
        return None

    @staticmethod
    def has_ready_events(db: sqlite3.Connection, task_id: str) -> bool:
        row = db.execute("SELECT 1 FROM events WHERE task_id=? AND state='ready' LIMIT 1", (task_id,)).fetchone()
        return row is not None

    @staticmethod
    def count_ready(db: sqlite3.Connection, task_id: str) -> int:
        return db.execute("SELECT count(*) FROM events WHERE task_id=? AND state='ready'", (task_id,)).fetchone()[0]

    @staticmethod
    def list_task_labels(db: sqlite3.Connection, task_id: str) -> list[IssueLabel]:
        """按信源会话合并最新标签，本地续聊不覆盖工单标签。

        Args:
            db: 当前事务的连接。
            task_id: 所属任务。

        Returns:
            各会话最近一次明确提供的标签去重结果，显式空列表会清除该会话的旧标签。
        """
        threads = set()
        labels = {}
        for row in db.execute("SELECT data FROM events WHERE task_id=? ORDER BY rowid DESC", (task_id,)):
            event = json.loads(row["data"])
            # 旧记录缺字段时继续向前查找，显式空列表则代表主动清除。
            if event.get("source") != "coding" or "labels" not in event:
                continue
            thread = (event["source_instance"], event["thread_id"])
            if thread in threads:
                continue
            threads.add(thread)
            for label in event["labels"]:
                key = (label["id"], label["name"], label["color"])
                labels.setdefault(key, label)
        return list(labels.values())

    @staticmethod
    def get_by_key(db: sqlite3.Connection, source_instance: str, event_id: str) -> sqlite3.Row | None:
        return db.execute(
            "SELECT task_id,data FROM events WHERE source_instance=? AND event_id=?", (source_instance, event_id)
        ).fetchone()

    @staticmethod
    def append_ready(db: sqlite3.Connection, task_id: str, trigger: Trigger, priority: int, worker_input: str) -> None:
        """持久化原事件和本次投递正文，等待调度器领取。

        Args:
            db: 当前事务的连接。
            task_id: 所属任务。
            trigger: 用于去重及恢复的原始输入。
            priority: 续聊输入优先于普通输入。
            worker_input: 实际交给 Worker 的正文，可能已合并澄清信息。
        """
        db.execute(
            """INSERT INTO events(source_instance,event_id,task_id,data,priority,state,worker_input)
                   VALUES (?,?,?,?,?,'ready',?)""",
            (
                trigger.source_instance,
                trigger.event_id,
                task_id,
                json.dumps(asdict(trigger), ensure_ascii=False),
                priority,
                worker_input,
            ),
        )

    @staticmethod
    def list_by_task(db: sqlite3.Connection, task_id: str) -> list[sqlite3.Row]:
        return db.execute("SELECT * FROM events WHERE task_id=? ORDER BY rowid", (task_id,)).fetchall()

    @staticmethod
    def list_trigger_data(db: sqlite3.Connection, task_id: str) -> list[sqlite3.Row]:
        return db.execute("SELECT data FROM events WHERE task_id=? ORDER BY rowid", (task_id,)).fetchall()

    @staticmethod
    def get_held_input(db: sqlite3.Connection, task_id: str, run_id: str) -> str | None:
        """查找因权限澄清而暂未发给执行后端的指令。

        Args:
            db: 当前事务的连接。
            task_id: 所属任务。
            run_id: 对应的运行标识。

        Returns:
            尚未产生原生回合的指令，不存在时为 None。
        """
        row = db.execute(
            """SELECT worker_input FROM events WHERE task_id=? AND run_id=?
                         AND state='done' AND native_turn IS NULL""",
            (task_id, run_id),
        ).fetchone()
        return row["worker_input"] if row else None

    @staticmethod
    def consolidate_clarification(
        db: sqlite3.Connection, task_id: str, source_instance: str, event_id: str, worker_input: str
    ) -> None:
        """将澄清上下文写入保留的事件，其余待投递事件标记为已处理。

        Args:
            db: 当前事务的连接。
            task_id: 所属任务。
            source_instance: 保留事件所属信源。
            event_id: 保留事件的编号。
            worker_input: 合并原指令和答复后的正文。
        """
        db.execute(
            """UPDATE events SET state='done' WHERE task_id=? AND state='ready'
                   AND (source_instance,event_id) != (?,?)""",
            (task_id, source_instance, event_id),
        )
        db.execute(
            "UPDATE events SET worker_input=? WHERE source_instance=? AND event_id=?",
            (worker_input, source_instance, event_id),
        )

    @staticmethod
    def supersede_pending_inputs(db: sqlite3.Connection, task_id: str, *, exclude_source: str) -> list[str]:
        """按顺序读取旧输入并标记已被替代，避免合并后重复执行。

        Args:
            db: 当前事务的连接。
            task_id: 所属任务。
            exclude_source: 必须保留的内部事件来源。

        Returns:
            按入库顺序排列的被替代正文。
        """
        rows = db.execute(
            """SELECT worker_input FROM events WHERE task_id=? AND state='ready'
                          AND source_instance!=? ORDER BY rowid""",
            (task_id, exclude_source),
        ).fetchall()
        if rows:
            db.execute(
                """UPDATE events SET state='superseded' WHERE task_id=? AND state='ready'
                       AND source_instance!=?""",
                (task_id, exclude_source),
            )
        return [row["worker_input"] for row in rows]

    @staticmethod
    def prepend_latest_input(db: sqlite3.Connection, task_id: str, prefix: str) -> None:
        db.execute(
            """UPDATE events SET worker_input=? || worker_input WHERE rowid=(
                   SELECT max(rowid) FROM events WHERE task_id=? AND state='ready')""",
            (prefix, task_id),
        )

    @staticmethod
    def transfer_to_task(db: sqlite3.Connection, draft: str, target: str) -> None:
        db.execute("UPDATE events SET task_id=? WHERE task_id=?", (target, draft))

    @staticmethod
    def confirm_delivery(
        db: sqlite3.Connection, task_id: str, run_id: str, session_id: str, turn_id: str | None
    ) -> bool:
        """按原投递的完整身份确认结果，只有未知状态允许转为已处理。

        Args:
            db: 当前事务的连接。
            task_id: 所属任务。
            run_id: 对应的运行标识。
            session_id: 已核对的会话。
            turn_id: 原生回合，缺失时必须有匹配的本地完成回执。

        Returns:
            恰好更新一条事件时为 True。
        """
        if turn_id is None and not DeliveryDAO.get_completed(db, task_id, run_id, session_id, None):
            return False
        changed = db.execute(
            """UPDATE events SET state='done' WHERE task_id=? AND run_id=?
                             AND native_session=? AND native_turn IS ? AND state='uncertain'""",
            (task_id, run_id, session_id, turn_id),
        )
        return changed.rowcount == 1

    @staticmethod
    def get_next_ready(db: sqlite3.Connection, allow_new: bool) -> sqlite3.Row | None:
        """按优先级和入库顺序选择未运行且未被验证占用的任务输入。

        Args:
            db: 当前事务的连接。
            allow_new: 为 False 时仅选择优先级为 1 的续聊输入。

        Returns:
            候选事件，没有可执行项时为 None。该查询本身不领取任务。
        """
        return db.execute(
            """SELECT e.* FROM events e JOIN tasks t ON e.task_id=t.id WHERE e.state='ready'
                           AND t.status='queued' AND t.stage='work' AND t.run_id IS NULL
                           AND NOT EXISTS (SELECT 1 FROM verification_runs v WHERE v.task_id=t.id
                                           AND v.status IN ('running','inconclusive') AND v.finished_at IS NULL)
                           AND (? OR e.priority=1) ORDER BY e.priority DESC,e.rowid LIMIT 1""",
            (allow_new,),
        ).fetchone()

    @staticmethod
    def start_run(db: sqlite3.Connection, source_instance: str, event_id: str, run_id: str) -> None:
        """标记本次领取并清空上一轮的原生回执。

        Args:
            db: 当前事务的连接。
            source_instance: 事件所属信源实例。
            event_id: 实例内的事件编号。
            run_id: 本次领取分配的运行标识。
        """
        db.execute(
            """UPDATE events SET state='running',run_id=?,native_session=NULL,native_turn=NULL
                   WHERE source_instance=? AND event_id=?""",
            (run_id, source_instance, event_id),
        )

    @staticmethod
    def save_session(db: sqlite3.Connection, task_id: str, run_id: str, session_id: str, turn_id: str | None) -> None:
        """仅更新运行中事件的原生回执，重复保存会话时保留已知回合。

        Args:
            db: 当前事务的连接。
            task_id: 所属任务。
            run_id: 对应的运行标识。
            session_id: 发送前记录的原生会话。
            turn_id: 输入被接收后取得的回合编号，尚未确认时为空。
        """
        db.execute(
            """UPDATE events SET native_session=?,native_turn=COALESCE(?,native_turn)
                   WHERE task_id=? AND run_id=? AND state='running'""",
            (session_id, turn_id, task_id, run_id),
        )

    @staticmethod
    def set_delivery_state(db: sqlite3.Connection, source_instance: str, event_id: str, state: DeliveryState) -> None:
        """按信源事件标识更新投递状态。

        Args:
            db: 当前事务的连接。
            source_instance: 事件所属信源实例。
            event_id: 实例内的事件编号。
            state: 本次处理确定的投递状态。
        """
        db.execute(
            "UPDATE events SET state=? WHERE source_instance=? AND event_id=?", (state, source_instance, event_id)
        )

    @staticmethod
    def set_run_state(
        db: sqlite3.Connection,
        task_id: str,
        run_id: str,
        state: DeliveryState,
        *,
        expected: DeliveryState | None = None,
    ) -> None:
        """按任务和运行标识更新投递状态，可限制变更前的状态。

        Args:
            db: 当前事务的连接。
            task_id: 所属任务。
            run_id: 对应的运行标识。
            state: 要写入的投递状态。
            expected: 仅变更符合预期的事件，省略时不检查原状态。
        """
        if expected is None:
            db.execute("UPDATE events SET state=? WHERE task_id=? AND run_id=?", (state, task_id, run_id))
        else:
            db.execute(
                "UPDATE events SET state=? WHERE task_id=? AND run_id=? AND state=?", (state, task_id, run_id, expected)
            )

    @staticmethod
    def get_task_cursor(db: sqlite3.Connection, task_id: str) -> int:
        """查询任务的最新事件位置，包含内部事件。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。

        Returns:
            最新事件的 rowid，没有事件时为 0。
        """
        return db.execute("SELECT COALESCE(MAX(rowid),0) FROM events WHERE task_id=?", (task_id,)).fetchone()[0]

    @staticmethod
    def list_owner_messages(db: sqlite3.Connection, task: sqlite3.Row, after: int = 0) -> list[sqlite3.Row]:
        """按入库顺序读取原信源和本地用户的指令，排除内部事件。

        Args:
            db: 当前事务的连接。
            task: 任务及所属信源。
            after: 跳过此游标及之前的事件。

        Returns:
            带事件游标的指令记录。
        """
        return db.execute(
            """SELECT rowid AS cursor,* FROM events WHERE task_id=? AND rowid>?
            AND ((source_instance=? AND json_extract(data,'$.source')=?)
                 OR json_extract(data,'$.source')='localhost') ORDER BY rowid""",
            (task["id"], after, task["source_instance"], task["source"]),
        ).fetchall()

    @staticmethod
    def get_ready_key(db: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
        """查询任务队首事件的标识。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。

        Returns:
            信源实例和事件 ID，队列为空时为 None。
        """
        return db.execute(
            """SELECT source_instance,event_id FROM events WHERE task_id=? AND state='ready'
                          ORDER BY priority DESC,rowid LIMIT 1""",
            (task_id,),
        ).fetchone()
