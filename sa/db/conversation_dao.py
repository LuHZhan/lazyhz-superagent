"""任务消息与讨论串关联的读写。"""

import sqlite3
from typing import NotRequired, TypedDict


class Handoff(TypedDict):
    runId: str
    commits: dict[str, str]


class MessageView(TypedDict):
    id: str
    role: str
    text: str
    at: str
    attachmentIds: NotRequired[list[str]]
    handoff: NotRequired[Handoff]


class ConversationDAO:
    @staticmethod
    def insert_message(db: sqlite3.Connection, message_id: str, task_id: str, role: str, text: str, at: str) -> None:
        db.execute(
            "INSERT INTO messages(id,task_id,role,text,at) VALUES (?,?,?,?,?)", (message_id, task_id, role, text, at)
        )

    @staticmethod
    def list_messages(db: sqlite3.Connection, task_id: str) -> list[sqlite3.Row]:
        return db.execute("SELECT id,role,text,at FROM messages WHERE task_id=? ORDER BY rowid", (task_id,)).fetchall()

    @staticmethod
    def list_supplements(db: sqlite3.Connection, task_id: str, instruction: str) -> list[dict[str, str]]:
        """读取验证输入和工作台判断版本变化所用的补充消息。

        Args:
            db: 当前事务。
            task_id: 任务 ID。
            instruction: 已单独提供的初始指令。

        Returns:
            按对话顺序排列的补充消息 ID 和正文。
        """
        rows = db.execute(
            """SELECT id AS message_id,text FROM messages
                             WHERE task_id=? AND role='user' AND text<>? ORDER BY rowid""",
            (task_id, instruction),
        )
        return [dict(row) for row in rows]

    @staticmethod
    def link_attachments(db: sqlite3.Connection, message_id: str, keys: list[str]) -> None:
        """在新建消息的事务中按顺序关联本次材料。

        Args:
            db: 当前事务。
            message_id: 本条用户消息的 ID。
            keys: 材料入库时生成的去重键。
        """
        db.executemany(
            "INSERT INTO message_attachments(message_id,reference_key) VALUES (?,?)",
            [(message_id, key) for key in dict.fromkeys(keys)],
        )

    @staticmethod
    def messages_with_attachments(db: sqlite3.Connection, task_id: str) -> list[MessageView]:
        """返回对话及每条消息关联的本任务附件 ID。合并任务后按去重键找目标附件。

        Args:
            db: 当前事务。
            task_id: 任务 ID。

        Returns:
            按发送顺序排列的消息，未记录关联的历史消息不推断附件归属。
        """
        messages: dict[str, MessageView] = {
            row["id"]: MessageView(**dict(row)) for row in ConversationDAO.list_messages(db, task_id)
        }
        links = db.execute(
            """SELECT m.id, a.id FROM messages m
               JOIN message_attachments l ON m.id=l.message_id
               JOIN task_attachments a ON a.task_id=m.task_id AND a.reference_key=l.reference_key
               WHERE m.task_id=? ORDER BY l.rowid""",
            (task_id,),
        )
        for message_id, attachment_id in links:
            messages[message_id].setdefault("attachmentIds", []).append(attachment_id)
        return list(messages.values())

    @staticmethod
    def link_thread(db: sqlite3.Connection, task_id: str, source_instance: str, thread_id: str) -> None:
        db.execute(
            "INSERT OR IGNORE INTO threads(task_id,source_instance,thread_id) VALUES (?,?,?)",
            (task_id, source_instance, thread_id),
        )

    @staticmethod
    def transfer_history(db: sqlite3.Connection, draft: str, target: str) -> None:
        """将消息转到目标任务，并按讨论串去重合并关联关系。

        Args:
            db: 当前事务。
            draft: 合并后不再保留讨论串的草稿。
            target: 接收消息和讨论串的目标任务。
        """
        db.execute(
            """INSERT OR IGNORE INTO threads(task_id,source_instance,thread_id)
                   SELECT ?,source_instance,thread_id FROM threads WHERE task_id=?""",
            (target, draft),
        )
        db.execute("DELETE FROM threads WHERE task_id=?", (draft,))
        db.execute("UPDATE messages SET task_id=? WHERE task_id=?", (target, draft))

    @staticmethod
    def get_message_time(
        db: sqlite3.Connection, task_id: str, question_id: str | None, *, role: str | None = None
    ) -> str | None:
        """按任务和问题查询消息时间。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            question_id: 问题消息 ID。
            role: 指定时仅匹配该角色发送的消息。

        Returns:
            消息时间，未找到匹配的消息时为 None。
        """
        row = db.execute(
            """SELECT at FROM messages WHERE task_id=? AND id=?
                         AND (? IS NULL OR role=?)""",
            (task_id, question_id, role, role),
        ).fetchone()
        return row["at"] if row else None
