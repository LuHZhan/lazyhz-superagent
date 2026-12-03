"""Persist owner permission intent separately from Worker resource requests."""

from __future__ import annotations

import json

from ..workers.permissions import permission_context, validate_interpretation
from .store import Store, identifier


def config_identity(repo) -> str:
    return json.dumps([str(repo.clone_path), repo.remote_url, repo.base_branch], ensure_ascii=False)


class TaskPermissions:
    def __init__(self, store: Store, repositories):
        self.store = store
        self.repositories = repositories

    @staticmethod
    def messages(db, task, after=0):
        # These events have passed the source/localhost identity checks. Worker
        # outputs, BUG bodies and system-generated preparation events are absent.
        return db.execute("""SELECT rowid AS cursor,* FROM events WHERE task_id=? AND rowid>?
            AND ((source_instance=? AND json_extract(data,'$.source')=?)
                 OR json_extract(data,'$.source')='localhost') ORDER BY rowid""",
            (task["id"], after, task["source_instance"], task["source"])).fetchall()

    def head(self, db, task) -> int:
        rows = self.messages(db, task)
        return rows[-1]["cursor"] if rows else 0

    def pending(self, db, task) -> bool:
        if not self.repositories(task):
            return False
        progress = db.execute("SELECT cursor FROM permission_progress WHERE task_id=?", (task["id"],)).fetchone()
        return self.head(db, task) > (progress["cursor"] if progress else 0)

    def effects(self, db, task, repo) -> dict:
        item = db.execute("SELECT * FROM repository_permissions WHERE task_id=? AND repo_id=?",
                          (task["id"], repo.id)).fetchone()
        if item:
            if item["config"] != config_identity(repo):
                return {"read": "ask", "write": "ask"}
            return {"read": item["read_effect"], "write": item["write_effect"]}
        # An explicit old approval survives migration; automatic write decisions
        # require interpretation of the original owner instruction first.
        old = db.execute("SELECT * FROM repository_requests WHERE task_id=? AND repo_id=?",
                         (task["id"], repo.id)).fetchone()
        approved = old and old["config"] == config_identity(repo) and old["granted_decision"] == "approve"
        return {"read": "allow" if repo.auto_read or repo.auto_repair or approved else "ask",
                "write": "allow" if approved and old["granted_access"] == "write" else "ask"}

    def begin(self, db, task, run_id):
        progress = db.execute("SELECT cursor FROM permission_progress WHERE task_id=?", (task["id"],)).fetchone()
        rows = self.messages(db, task, progress["cursor"] if progress else 0)[:64]
        repos = self.repositories(task)
        if not rows or not repos:
            return None
        if db.execute("SELECT 1 FROM permission_batches WHERE task_id=? AND state IN ('running','uncertain')",
                      (task["id"],)).fetchone():
            raise ValueError("原权限解析尚未核对，不能重新发送")
        context = {"messages": [],
                   "repositories": [{"id": repo.id, "role": repo.role, "description": repo.description}
                                    for repo in repos.values()],
                   "current": [{"repository_id": repo.id, **self.effects(db, task, repo)} for repo in repos.values()],
                   "clarifications": []}
        cursor = progress["cursor"] if progress else 0
        for row in rows:
            value = json.loads(row["data"])
            key = f"event:{row['cursor']}"
            message = {"id": key, "text": value["content"]}
            clarification = []
            if value.get("reply_to"):
                question = db.execute("""SELECT m.text FROM permission_batches b JOIN messages m
                    ON b.question_id=m.id WHERE b.task_id=? AND b.question_id=?""",
                    (task["id"], value["reply_to"])).fetchone()
                if question:
                    clarification = [{"message_id": key, "question": question["text"]}]
            candidate = context | {"messages": context["messages"] + [message],
                                   "clarifications": context["clarifications"] + clarification}
            # Never shorten an instruction: truncation can remove a negation or
            # change its repository scope. Advance only past complete messages.
            if len(json.dumps(candidate, ensure_ascii=False).encode("utf-8")) > 262144:
                if not context["messages"]:
                    raise ValueError("单条权限指令与仓库上下文超过 256 KiB，不能截断授权文字，请拆分指令")
                break
            if not isinstance(message["text"], str) or not 0 < len(message["text"]) <= 40000:
                if not context["messages"]:
                    raise ValueError("单条权限指令须为 1–40000 字，不能截断授权文字，请拆分指令")
                break
            context, cursor = candidate, row["cursor"]
        context = permission_context(context)
        batch_id = identifier()
        db.execute("""INSERT INTO permission_batches(id,task_id,run_id,cursor,context,configs,state)
            VALUES (?,?,?,?,?,?,'running')""", (batch_id, task["id"], run_id, cursor,
                json.dumps(context, ensure_ascii=False),
                json.dumps({key: config_identity(repo) for key, repo in repos.items()})))
        return dict(db.execute("SELECT * FROM permission_batches WHERE id=?", (batch_id,)).fetchone())

    def apply(self, db, task, batch, value) -> str | None:
        current = db.execute("SELECT * FROM permission_batches WHERE id=? AND task_id=?",
                             (batch["id"], task["id"])).fetchone()
        if not current or current["state"] not in ("running", "uncertain"):
            raise ValueError("权限解析批次已处理或不属于本任务")
        context = json.loads(current["context"])
        validated = validate_interpretation(context, value)
        repos = self.repositories(task)
        if {key: config_identity(repo) for key, repo in repos.items()} != json.loads(current["configs"]):
            raise ValueError("权限解析期间仓库配置已改变，请核对后重试")
        question_parts = []
        for decision in validated["decisions"]:
            revision = int(decision["message_id"].removeprefix("event:"))
            if decision["question"]:
                question_parts.append(decision["question"])
            for change in decision["changes"]:
                repo = repos[change["repository_id"]]
                effects = self.effects(db, task, repo)
                revisions = self._revisions(db, task["id"], repo)
                grant = db.execute("SELECT * FROM repository_requests WHERE task_id=? AND repo_id=?",
                                   (task["id"], repo.id)).fetchone()
                for access in ("read", "write"):
                    # A formal approval is newer evidence than an earlier message.
                    approved_later = (grant and grant["granted_decision"] == "approve"
                        and grant["config"] == config_identity(repo) and (grant["granted_cursor"] or 0) >= revision
                        and (access == "read" or grant["granted_access"] == "write"))
                    if change[access] != "keep" and not approved_later and revisions[access] < revision:
                        effects[access] = change[access]
                        revisions[access] = revision
                if effects["read"] == "deny":
                    effects["write"] = "deny"
                    revisions["write"] = max(revisions.values())
                elif effects["read"] == "ask" and effects["write"] == "allow":
                    # Unknown read access cannot leave write enabled, but must
                    # never weaken an explicit write denial to a question.
                    effects["write"] = "ask"
                    revisions["write"] = max(revisions.values())
                self._save(db, task["id"], repo, effects, revisions)
        db.execute("""INSERT INTO permission_progress VALUES (?,?) ON CONFLICT(task_id)
            DO UPDATE SET cursor=MAX(cursor,excluded.cursor)""", (task["id"], current["cursor"]))
        db.execute("UPDATE permission_batches SET state='applied',result=?,error=NULL WHERE id=?",
                   (json.dumps(validated, ensure_ascii=False), current["id"]))
        # A newer accepted instruction takes precedence over asking an older question.
        if question_parts and not self.pending(db, task):
            question_id = self.store.add_message(db, task["id"], "assistant", "\n".join(dict.fromkeys(question_parts)))
            db.execute("UPDATE permission_batches SET question_id=? WHERE id=?", (question_id, current["id"]))
            return question_id
        return None

    @staticmethod
    def _revisions(db, task_id, repo):
        old = db.execute("SELECT * FROM repository_permissions WHERE task_id=? AND repo_id=?",
                         (task_id, repo.id)).fetchone()
        if old and old["config"] == config_identity(repo):
            return {access: old[access + "_revision"] for access in ("read", "write")}
        return {"read": 0, "write": 0}

    @staticmethod
    def _save(db, task_id, repo, effects, revisions):
        db.execute("""INSERT INTO repository_permissions
            (task_id,repo_id,config,read_effect,write_effect,revision,read_revision,write_revision)
            VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(task_id,repo_id) DO UPDATE SET config=excluded.config,
            read_effect=excluded.read_effect,write_effect=excluded.write_effect,revision=excluded.revision,
            read_revision=excluded.read_revision,write_revision=excluded.write_revision""",
            (task_id, repo.id, config_identity(repo), effects["read"], effects["write"],
             max(revisions.values()), revisions["read"], revisions["write"]))

    def decide(self, db, task, repo, access, approved):
        effects = self.effects(db, task, repo)
        revisions = self._revisions(db, task["id"], repo)
        cursor = self.head(db, task)
        if approved:
            effects["read"] = "allow"
            revisions["read"] = cursor
            if access == "write":
                effects["write"] = "allow"
                revisions["write"] = cursor
        else:
            effects[access] = "deny"
            revisions[access] = cursor
            if access == "read":
                effects["write"] = "deny"
                revisions["write"] = cursor
        self._save(db, task["id"], repo, effects, revisions)
