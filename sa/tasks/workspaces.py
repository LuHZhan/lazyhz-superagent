"""Authorize repository requests and schedule durable, task-scoped Git preparation."""

from __future__ import annotations

import json
import sqlite3
import re
from pathlib import Path
from dataclasses import asdict

from ..repositories import Repository, RepositoryCatalog, prepare_worktree
from ..sources.trigger import Trigger
from ..workers.scope import allows_repository, reply_allows_repository
from .store import Store, identifier


PREPARE = "sa:prepare"
FEEDBACK = "sa:workspace"


def _config_identity(repo: Repository) -> str:
    # Local approvals must not follow a repository ID to another clone or base branch.
    return json.dumps([str(repo.clone_path), repo.remote_url, repo.base_branch], ensure_ascii=False)


class TaskWorkspaces:
    def __init__(self, store: Store, catalog: RepositoryCatalog | None):
        self.store = store
        self.catalog = catalog
        self.source_projects: dict[str, str] = {}
        self.clone_root: Path | None = None
        self.prepare_environment = None

    def _repositories(self, task: sqlite3.Row) -> dict[str, Repository]:
        project = self.source_projects.get(task["source_instance"])
        return self.catalog.for_project(project) if project and self.catalog else {}

    def worker_context(self, row, task: dict) -> None:
        repos = self._repositories(row)
        if repos:
            task["repositoryCatalog"] = [
                {"id": r.id, "description": r.description, "role": r.role, "environment": r.environment} for r in repos.values()
            ]
        task["repositoryRequests"] = [
            {"repositoryId": r["repoId"], "status": r["status"], "reason": r["reason"],
             "access": r["access"], "grantedAccess": r["grantedAccess"]}
            for r in task["repositories"]
        ]

    @staticmethod
    def instruction_cursor(db, task) -> int:
        return db.execute("""SELECT COALESCE(MAX(rowid),0) FROM events WHERE task_id=?
                          AND source_instance IN (?, 'localhost')""",
                          (task["id"], task["source_instance"])).fetchone()[0]

    def _permitted(self, db, task, repo, request) -> bool:
        approved = request is not None and request["decision"] == "approve"
        access = request["access"] if request is not None else "write"
        if not ((repo.auto_read if access == "read" else repo.auto_repair) or approved):
            return False
        after = request["decision_cursor"] if approved else 0
        rows = db.execute("""SELECT source_instance,data FROM events WHERE task_id=? AND rowid>?
                             AND source_instance IN (?, 'localhost') ORDER BY rowid""",
                          (task["id"], after, task["source_instance"]))
        commands = []
        for row in rows:
            text = json.loads(row["data"])["content"]
            if access == "read":
                # A write-only restriction does not prohibit reading dependencies.
                # Explicit read restrictions are deferred to a repository-specific approval.
                if re.search(r"(?:只|仅|不许|不准|不得|不要|不可|不能|禁止|别|停止|暂停).{0,24}"
                             r"(?:看|查|读|访问|操作|接触|打开|使用)|"
                             r"\b(?:do not|don't|must not|forbid|only).{0,32}(?:read|access|open|use)\b", text, re.I):
                    return False
                continue
            if row["source_instance"] == "localhost":
                # Material supplied in an ordinary reply may narrow, never grant, write access.
                if not reply_allows_repository(text, repo.id, repo.role):
                    return False
            else:
                commands.append(text)
        return True if access == "read" else (allows_repository(commands, repo.id, repo.role) if commands else approved)

    @staticmethod
    def _enqueue(db, task, source: str, text: str) -> None:
        trigger = Trigger(source, source, identifier(), "task:" + task["id"], task["issue"],
                          task["title"], "sa", text, task_id=task["id"])
        db.execute("""INSERT INTO events(source_instance,event_id,task_id,data,priority,state,worker_input)
                      VALUES (?,?,?,?,1,'ready',?)""", (source, trigger.event_id, task["id"],
                      json.dumps(asdict(trigger), ensure_ascii=False), text))
        db.execute("""UPDATE tasks SET status=CASE WHEN hold_reason IS NULL THEN 'queued' ELSE 'paused' END,
                      stage='work',question_id=NULL,run_id=NULL,error=hold_reason WHERE id=?""", (task["id"],))

    def _ask(self, db, task, repo_id: str, reason: str) -> None:
        request = db.execute("SELECT access FROM repository_requests WHERE task_id=? AND repo_id=?",
                             (task["id"], repo_id)).fetchone()
        verb = "读取" if request["access"] == "read" else "修改"
        question = self.store.add_message(db, task["id"], "assistant",
            f"需要{verb}仓库 {repo_id}。原因：{reason}。是否允许这张任务{verb}该仓库？")
        db.execute("""UPDATE repository_requests SET status='pending',question_id=?,decision=NULL,
                      decision_cursor=NULL,error=NULL WHERE task_id=? AND repo_id=?""",
                   (question, task["id"], repo_id))
        db.execute("""UPDATE tasks SET status='waiting',run_id=NULL,question_id=?,error=NULL WHERE id=?""",
                   (question, task["id"]))

    def request(self, db, task_id: str, repo_id: str, reason: str, access: str = "write") -> None:
        if access not in ("read", "write"):
            raise ValueError("仓库权限只能是 read 或 write")
        task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        repo = self._repositories(task).get(repo_id)
        if repo is None:
            # Paths are resolved exclusively through the installed catalog.
            question = self.store.add_message(db, task_id, "assistant",
                f"本项目没有登记仓库 {repo_id}。这张任务应使用哪个已登记的仓库？")
            db.execute("UPDATE tasks SET status='waiting',question_id=?,error=NULL,run_id=NULL WHERE id=?",
                       (question, task_id))
            return
        existing = db.execute("SELECT * FROM repository_requests WHERE task_id=? AND repo_id=?",
                              (task_id, repo_id)).fetchone()
        cursor = self.instruction_cursor(db, task)
        upgrade = existing and existing["status"] == "ready" and existing["access"] == "read" and access == "write"
        renewed = existing and existing["status"] in ("ready", "denied") and cursor > existing["request_cursor"]
        if existing and not (upgrade or renewed):
            if existing["status"] == "pending":
                db.execute("UPDATE tasks SET status='waiting',question_id=?,run_id=NULL WHERE id=?",
                           (existing["question_id"], task_id))
            else:
                # A repeated model request is not a new approval or a new Git job.
                message = f"仓库 {repo_id} 已处理，状态为 {existing['status']}。"
                self.store.add_message(db, task_id, "system", message)
                more = db.execute("SELECT 1 FROM events WHERE task_id=? AND state='ready' LIMIT 1",
                                  (task_id,)).fetchone()
                db.execute("UPDATE tasks SET status=?,run_id=NULL,error=NULL WHERE id=?",
                           ("queued" if more else "completed", task_id))
            return
        if existing:
            db.execute("""UPDATE repository_requests SET access=?,reason=?,decision=NULL,decision_cursor=NULL,
                          question_id=NULL,status='preparing',request_cursor=? WHERE task_id=? AND repo_id=?""",
                       (access, reason, cursor, task_id, repo_id))
        else:
            db.execute("""INSERT INTO repository_requests(task_id,repo_id,reason,status,config,access,workspace_kind,request_cursor)
                          VALUES (?,?,?,'preparing',?,?,?,?)""", (task_id, repo_id, reason, _config_identity(repo),
                          access, "clone" if self.clone_root else "worktree", cursor))
        current = db.execute("SELECT * FROM repository_requests WHERE task_id=? AND repo_id=?", (task_id, repo_id)).fetchone()
        if self._permitted(db, task, repo, current):
            self._enqueue(db, task, PREPARE, repo_id)
        else:
            self._ask(db, task, repo_id, reason)

    def decide(self, db, task_id: str, question: str, decision: str) -> None:
        if decision not in ("approve", "deny"):
            raise ValueError("请选择允许或拒绝")
        request = db.execute("SELECT * FROM repository_requests WHERE task_id=? AND question_id=?",
                             (task_id, question)).fetchone()
        if not request:
            raise ValueError("找不到这张任务的仓库授权问题")
        if request["decision"] == decision:
            return
        task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if request["status"] != "pending" or task["question_id"] != question:
            raise ValueError("该仓库请求已处理或问题已变更")
        repo_id = request["repo_id"]
        approved = decision == "approve"
        verb = "读取" if request["access"] == "read" else "修改"
        message = ("允许" if approved else "拒绝") + f"这张任务{verb}仓库 {repo_id}"
        self.store.add_message(db, task_id, "user", message)
        cursor = db.execute("SELECT COALESCE(MAX(rowid),0) FROM events WHERE task_id=?", (task_id,)).fetchone()[0]
        db.execute("""UPDATE repository_requests SET decision=?,decision_cursor=?,status=?
                      WHERE task_id=? AND repo_id=?""",
                   (decision, cursor, "preparing" if approved else "denied", task_id, repo_id))
        self._enqueue(db, task, PREPARE if approved else FEEDBACK, repo_id if approved else message)

    def prepare(self, run) -> None:
        task_id, repo_id = run.task["id"], run.text
        with self.store.transaction() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if task["run_id"] != run.id:
                return
            if task["status"] != "running":
                db.execute("UPDATE events SET state='ready' WHERE run_id=?", (run.id,))
                db.execute("UPDATE tasks SET run_id=NULL WHERE id=?", (task_id,))
                return
            request = db.execute("SELECT * FROM repository_requests WHERE task_id=? AND repo_id=?",
                                 (task_id, repo_id)).fetchone()
            repo = self._repositories(task).get(repo_id)
            valid = repo and request and _config_identity(repo) == request["config"]
            if valid and not self._permitted(db, task, repo, request):
                db.execute("UPDATE events SET state='done' WHERE run_id=?", (run.id,))
                self._ask(db, task, repo_id, request["reason"])
                return
            db.execute("""UPDATE repository_requests SET status='preparing',error=NULL
                          WHERE task_id=? AND repo_id=?""", (task_id, repo_id))
        # Git may fetch a remote; never hold the task database lock across that operation.
        try:
            if not valid:
                raise ValueError("仓库配置缺失或与受理时不同，请核对原 clone、远端和开发分支")
            if request["workspace_kind"] == "clone":
                from ..repositories.clones import prepare_clone
                if self.clone_root is None:
                    raise ValueError("原任务使用独立 clone，需要启用工作区执行配置后恢复")
                workspace = prepare_clone(repo, task_id, task["issue"], self.clone_root)
            else:
                workspace = prepare_worktree(repo, task_id, task["issue"])
            if self.prepare_environment and request["workspace_kind"] == "clone":
                self.prepare_environment(task_id, run.id, repo, workspace, request["access"])
        except (ValueError, OSError, RuntimeError) as exc:
            with self.store.transaction() as db:
                db.execute("UPDATE repository_requests SET status='failed',error=? WHERE task_id=? AND repo_id=?",
                           (str(exc), task_id, repo_id))
                db.execute("UPDATE events SET state='ready' WHERE run_id=?", (run.id,))
                db.execute("""UPDATE tasks SET status=CASE WHEN hold_reason IS NULL THEN 'failed' ELSE 'paused' END,
                           error=COALESCE(hold_reason,?),run_id=NULL WHERE id=? AND run_id=?""",
                           (str(exc), task_id, run.id))
            return
        with self.store.transaction() as db:
            task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            db.execute("""UPDATE repository_requests SET status='ready',branch=?,base_sha=?,worktree_path=?,error=NULL,
                       granted_access=access,granted_decision=decision,granted_cursor=decision_cursor
                       WHERE task_id=? AND repo_id=?""",
                       (workspace.branch, workspace.base_sha, str(workspace.path), task_id, repo_id))
            db.execute("UPDATE events SET state='done' WHERE run_id=?", (run.id,))
            self._enqueue(db, task, FEEDBACK, f"仓库 {repo_id} 的工作区已准备。基线 {workspace.base_sha}。")
