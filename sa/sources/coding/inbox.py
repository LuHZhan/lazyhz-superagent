"""Reviewable CODING defects and optional instructions from owner comments."""

import json
from dataclasses import asdict
from typing import TYPE_CHECKING
from urllib.parse import quote

from ..trigger import Trigger

if TYPE_CHECKING:
    from ...tasks.store import Store


def approval_event(issue: str) -> str:
    return f"workbench-approval:{issue}"


class DefectInbox:
    def __init__(self, store: "Store"):
        self.store = store

    def sync(self, instance: str, defects: list[dict]) -> None:
        with self.store.transaction() as db:
            db.execute("UPDATE coding_inbox SET visible=0 WHERE source_instance=?", (instance,))
            db.executemany("""INSERT INTO coding_inbox(source_instance,issue,data,visible)
                              VALUES (?,?,?,1) ON CONFLICT(source_instance,issue)
                              DO UPDATE SET data=excluded.data,visible=1""",
                           [(instance, row["issue"], json.dumps(row, ensure_ascii=False)) for row in defects])

    def suggest(self, trigger: Trigger, created: float) -> None:
        with self.store.transaction() as db:
            db.execute("""UPDATE coding_inbox SET draft=?,draft_at=?,draft_id=?
                          WHERE source_instance=? AND issue=? AND visible=1
                          AND (draft_at IS NULL OR draft_at < ?)
                          AND (draft_id IS NULL OR draft_id != ?)""",
                       (json.dumps(asdict(trigger), ensure_ascii=False), created, trigger.event_id,
                        trigger.source_instance, trigger.issue, created, trigger.event_id))

    def snapshot(self, instance: str, issue: str | None = None) -> list[dict]:
        with self.store.transaction() as db:
            rows = db.execute("""SELECT c.data,c.draft,c.draft_id,i.closed,
                           COALESCE(e.task_id, (
                               SELECT t.id FROM tasks t WHERE t.source='coding'
                               AND t.source_instance=c.source_instance AND t.issue=c.issue
                               AND t.stage!='skipped' ORDER BY t.rowid DESC LIMIT 1
                           )) AS task_id
                           FROM coding_inbox c JOIN issues i USING(source_instance,issue)
                           LEFT JOIN events e ON e.source_instance=c.source_instance
                           AND e.event_id=? || c.issue
                           WHERE c.source_instance=? AND c.visible=1 AND i.in_scope=1
                           AND (? IS NULL OR c.issue=?)
                           ORDER BY length(c.issue) DESC,c.issue DESC""", (approval_event(""), instance, issue, issue))
            return [{**json.loads(row["data"]), "closed": bool(row["closed"]),
                     "taskId": row["task_id"], "draftId": row["draft_id"],
                     "suggestedInstruction": json.loads(row["draft"])["content"] if row["draft"] else ""}
                    for row in rows]

    def draft(self, instance: str, issue: str, draft_id: str | None) -> Trigger | None:
        with self.store.transaction() as db:
            row = db.execute("""SELECT draft,draft_id FROM coding_inbox
                                WHERE source_instance=? AND issue=? AND visible=1""", (instance, issue)).fetchone()
        if row is None or row["draft_id"] != draft_id:
            raise ValueError("缺陷指令已更新，请刷新后重新核对")
        return Trigger(**json.loads(row["draft"])) if row["draft"] else None


def defect_url(instance: str, project: str, issue: str) -> str:
    host = instance.removeprefix("coding:").split("/", 1)[0]
    return f"https://{host}/p/{quote(project, safe='')}/bug-tracking/issues/{issue}"
