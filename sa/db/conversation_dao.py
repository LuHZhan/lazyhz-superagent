"""任务消息与讨论串关联的读写。"""

import sqlite3


class ConversationDAO:
    @staticmethod
    def insert_message(db: sqlite3.Connection, message_id: str, task_id: str, role: str, text: str, at: str) -> None:
        db.execute("INSERT INTO messages(id,task_id,role,text,at) VALUES (?,?,?,?,?)",
                   (message_id, task_id, role, text, at))

    @staticmethod
    def list_messages(db: sqlite3.Connection, task_id: str) -> list[sqlite3.Row]:
        return db.execute("SELECT id,role,text,at FROM messages WHERE task_id=? ORDER BY rowid", (task_id,)).fetchall()

    @staticmethod
    def link_thread(db: sqlite3.Connection, task_id: str, source_instance: str, thread_id: str) -> None:
        db.execute("INSERT OR IGNORE INTO threads(task_id,source_instance,thread_id) VALUES (?,?,?)",
                   (task_id, source_instance, thread_id))

    @staticmethod
    def transfer_history(db: sqlite3.Connection, draft: str, target: str) -> None:
        """合并重复讨论串，并将草稿消息转到目标任务。"""
        db.execute("""INSERT OR IGNORE INTO threads(task_id,source_instance,thread_id)
                   SELECT ?,source_instance,thread_id FROM threads WHERE task_id=?""", (target, draft))
        db.execute("DELETE FROM threads WHERE task_id=?", (draft,))
        db.execute("UPDATE messages SET task_id=? WHERE task_id=?", (target, draft))

    @staticmethod
    def get_message_time(db: sqlite3.Connection, task_id: str, question_id: str | None, *,
                         role: str | None = None) -> str | None:
        """按任务和问题查询消息时间。

        Args:
            db: 当前事务的连接。
            task_id: 任务 ID。
            question_id: 问题消息 ID。
            role: 指定时仅匹配该角色发送的消息。

        Returns:
            消息时间，未找到匹配的消息时为 None。
        """
        row = db.execute("""SELECT at FROM messages WHERE task_id=? AND id=?
                         AND (? IS NULL OR role=?)""", (task_id, question_id, role, role)).fetchone()
        return row["at"] if row else None
