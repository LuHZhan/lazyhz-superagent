"""Loopback-only HTTP interface used by the existing workbench."""

import json
import logging
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .db.task_dao import TaskDAO
from .errors import BackendError
from .sources.trigger import Trigger
from .tasks.materials import MAX_UPLOAD_BODY, decode_local_images

ASSETS = {
    "/verification": ("verification.html", "text/html; charset=utf-8"),
    "/verification.js": ("verification.js", "text/javascript; charset=utf-8"),
    "/verification-evidence.js": ("verification-evidence.js", "text/javascript; charset=utf-8"),
    "/repository-plans.js": ("repository-plans.js", "text/javascript; charset=utf-8"),
    "/skill-editor.js": ("skill-editor.js", "text/javascript; charset=utf-8"),
    "/verification.css": ("verification.css", "text/css; charset=utf-8"),
    "/": ("index.html", "text/html; charset=utf-8"),
    "/architecture": ("architecture.html", "text/html; charset=utf-8"),
    "/architecture.png": ("architecture.png", "image/png"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}

TRACE_ASSETS = {
    "/trace": ("trace.html", "text/html; charset=utf-8"),
    "/trace.js": ("trace.js", "text/javascript; charset=utf-8"),
    "/trace.css": ("trace.css", "text/css; charset=utf-8"),
}


class InvalidRequestBody(TypeError):
    """A client supplied JSON with an unsupported root type."""


def required(data: dict, field: str, limit: int = 12_000) -> str:
    value = data.get(field)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{field} 需要 1 至 {limit} 个字符")
    return value.strip()


def _creation_worker_type(data: dict[str, object], fields: set[str]) -> str | None:
    """限定创建请求字段，客户端只能指定本机登记的类型 ID。

    Args:
        data: 已解析的 JSON 请求。
        fields: 该入口专用的创建字段。

    Returns:
        原始类型 ID，只有省略字段时返回 None。
    """
    if data.keys() - fields - {"instruction", "criteria", "workerTypeId"}:
        raise ValueError("创建请求包含不支持的字段，Worker 配置只允许提交 workerTypeId")
    if "workerTypeId" not in data:
        return None
    value = data["workerTypeId"]
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 64:
        raise ValueError("workerTypeId 需要 1 至 64 个字符，首尾不能有空白")
    return value


class Workbench(ThreadingHTTPServer):
    daemon_threads = False
    allow_reuse_address = False

    def __init__(self, app, port: int):
        self.app = app
        package = Path(__file__).resolve().parent
        self.assets = package / "web_assets"
        if not self.assets.is_dir():
            self.assets = package.parent / "public"
        super().__init__(("127.0.0.1", port), WorkbenchRequest)
        self.origin = f"http://127.0.0.1:{self.server_port}"

    @property
    def access_url(self) -> str:
        return f"{self.origin}/"


class WorkbenchRequest(BaseHTTPRequestHandler):
    server: Workbench
    timeout = 10

    def log_message(self, format, *args):
        # Query strings and headers can contain private task data.
        pass

    def _response(self, status: int, data: bytes, mime: str) -> None:
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' blob:; object-src 'none'; frame-ancestors 'none'")
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status: int, obj: dict) -> None:
        self._response(status, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _body(self, limit: int = 100_000) -> dict:
        if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
            raise ValueError("请提交 application/json 格式的请求")
        size = int(self.headers.get("Content-Length") or "0")
        if not 0 < size <= limit:
            raise ValueError("请求正文大小无效")
        data = json.loads(self.rfile.read(size).decode("utf-8"))
        if not isinstance(data, dict):
            raise InvalidRequestBody("请求正文应为 JSON 对象")
        return data

    def _verification(self, task_id, action):
        app = self.server.app
        engine = app.service.verification
        if self.command == "GET":
            if action == "verification":
                query = parse_qs(urlsplit(self.path).query)
                self._json(200, engine.view(task_id, query.get("run", [None])[0]))
                return
            if action == "verification/preview":
                self._json(200, engine.preview_commits(task_id))
                return
            artifact = re.fullmatch(r"verification/artifacts/([\w-]+)", action)
            if artifact:
                row = engine.read_artifact(task_id, artifact[1])
                if row:
                    self._response(200, row["content"], row["mime_type"])
                    return
            self._json(404, {"error": "找不到此任务的验证记录"})
            return
        data = self._body()
        if action == "acceptance-criteria":
            if data.get("generate"):
                self._json(200, {"criteria": engine.draft(task_id)})
                return
            confirm = data.get("confirm", False)
            if not isinstance(confirm, bool):
                raise InvalidRequestBody("confirm 需要布尔值")
            if confirm:
                engine.confirm_criteria(task_id, data["criteria"], revision=data.get("revision"))
            else:
                engine.save_criteria_draft(task_id, data["criteria"], revision=data.get("revision"))
        elif action == "verification/plan":
            if "selections" in data:
                engine.select_plans(task_id, data["selections"], data["revision"])
            else:
                engine.save_plan(task_id, data["steps"], data.get("revision"))
        elif action == "verification/start":
            engine.start(task_id, data.get("revision"), data.get("planRevision"), data.get("commits"),
                         clarify_run_id=data.get("clarifyRunId"), clarification=data.get("clarification", ""))
        elif action == "verification/cancel":
            engine.cancel(task_id, required(data, "runId"))
        elif step := re.fullmatch(r"verification/steps/([\w.:-]+)/human-submit", action):
            engine.step_action(task_id, step[1], "human-submit", data)
        else:
            raise ValueError("未知验证操作")
        app.scheduler.wake()
        self._json(200, engine.view(task_id))

    def _handle(self) -> None:
        """处理工作台请求，查询 Trace 前先将草稿别名解析为当前任务。"""
        if self.headers.get("Host") != self.server.origin.removeprefix("http://"):
            self._json(403, {"error": "需要本地访问"})
            return
        path = urlsplit(self.path).path
        app = self.server.app
        if self.command == "GET" and path in ASSETS:
            name, mime = ASSETS[path]
            self._response(200, (self.server.assets / name).read_bytes(), mime)
            return
        if self.command == "GET" and path in TRACE_ASSETS:
            assets = app.trace.assets_path()
            if assets is None:
                self._json(404, {"error": "Trace 扩展未启用或未安装"})
                return
            name, mime = TRACE_ASSETS[path]
            self._response(200, (assets / name).read_bytes(), mime)
            return
        if self.headers.get("Origin", self.server.origin) != self.server.origin:
            self._json(403, {"error": "仅允许从本地工作台访问"})
            return
        if path == "/api/verification/skills/preview" and self.command == "POST" and app.mode in ("live", "worker"):
            self._json(200, app.service.verification.plans.preview_skill(self._body()))
            return
        if path == "/api/verification/resources" and self.command == "POST" and app.mode in ("live", "worker"):
            self._json(200, app.service.verification.plans.save_resource(self._body()))
            return
        if path == "/api/verification/plans" and app.mode in ("live", "worker"):
            plans = app.service.verification.plans
            if self.command == "GET":
                self._json(200, plans.inventory())
            else:
                self._json(200, plans.save_form(self._body()))
            return
        if self.command == "GET" and path == "/api/verification/skills":
            self._json(200, {"skills": app.service.verification.list_skills()})
            return
        inspection = re.fullmatch(r"/api/tasks/([\w-]+)/(acceptance-criteria|verification(?:/.*)?)", path)
        if inspection:
            self._verification(*inspection.groups())
            return
        if self.command == "GET" and path == "/api/state":
            self._json(200, app.snapshot())
            return
        if self.command == "POST" and path == "/api/worker-types/reload" and app.mode in ("worker", "live"):
            if self._body():
                raise ValueError("重载 Worker 类型不接受参数")
            self._json(200, app.reload_worker_types())
            return
        if self.command == "POST" and path == "/api/settings/router" and app.mode == "live":
            thinking = self._body().get("thinking")
            if thinking is not True and thinking is not False:
                raise ValueError("Router 深度思考设置应为布尔值")
            app.store.set_router_thinking(thinking)
            self._json(200, {"thinking": thinking})
            return
        approval = re.fullmatch(r"/api/coding/defects/([0-9]{1,18})/approve", path)
        if self.command == "POST" and approval and app.source and app.source.inbox:
            data = self._body()
            worker_type_id = _creation_worker_type(data, {"draftId", "workspaceKind", "mergeMode"})
            draft_id = required(data, "draftId", 128) if data.get("draftId") is not None else None
            workspace = data.get("workspaceKind", "clone")
            merge = data.get("mergeMode", "review")
            if workspace not in ("clone", "worktree") or merge not in ("review", "auto"):
                raise ValueError("工作区模式或 MR 交付方式无效")
            if workspace == "worktree" and not (app.workspace_tools and app.workspace_tools.worktree_enabled):
                raise ValueError("当前后台未启用 Docker worktree 工作区")
            if merge == "auto":
                raise ValueError("当前 CODING 接入尚未核验自动合并条件，请选择人工 Review")
            task_id = app.source.approve(approval[1], draft_id, required(data, "instruction"),
                                         workspace_kind=workspace, merge_mode=merge, worker_type_id=worker_type_id,
                                         criteria_draft=required(data, "criteria") if data.get("criteria") else "")
            app.scheduler.wake()
            self._json(200, {"taskId": task_id})
            return
        attachment_match = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)/attachments/([a-zA-Z0-9_-]+)", path)
        if self.command == "GET" and attachment_match:
            material = app.service.materials.read(*attachment_match.groups())
            if material is None:
                self._json(404, {"error": "附件不存在或尚未读取"})
                return
            mime, content = material
            self._response(200, content, mime)
            return
        trace_match = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)/trace", path)
        if self.command == "GET" and trace_match:
            if not app.trace.health()["enabled"]:
                self._json(404, {"error": "Trace 扩展未启用或未安装"})
                return
            task_id = trace_match[1]
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            if set(query) - {"after", "limit"} or any(len(values) != 1 for values in query.values()):
                raise ValueError("Trace 查询仅支持单个 after 和 limit")
            after, limit = int(query.get("after", ["0"])[0]), int(query.get("limit", ["200"])[0])
            if after < 0 or not 1 <= limit <= 500:
                raise ValueError("after 需非负，limit 需为 1 至 500")
            with app.store.transaction() as db:
                task_id = TaskDAO.get_canonical_id(db, task_id)
                if task_id is None:
                    self._json(404, {"error": "找不到这张任务"})
                    return
                aliases = TaskDAO.list_aliases(db, task_id)
            result = app.trace.query(task_id, after=after, limit=limit, related_task_ids=aliases)
            self._json(200, {**result, "taskId": task_id})
            return
        if self.command == "POST" and path == "/api/tasks" and app.mode in ("worker", "live"):
            data = self._body()
            worker_type_id = _creation_worker_type(data, {"eventId", "project", "title", "description"})
            description = data.get("description", "")
            if not isinstance(description, str) or len(description) > 12_000:
                raise ValueError("任务描述最多 12000 个字符")
            task_id = app.create_local_task(
                event_id=required(data, "eventId", 100), project=required(data, "project", 200),
                title=required(data, "title", 200), instruction=required(data, "instruction"),
                description=description, criteria_draft=data.get("criteria", ""), worker_type_id=worker_type_id)
            self._json(200, {"taskId": task_id})
            return
        if self.command == "POST" and path == "/api/demo" and app.mode == "demo":
            data = self._body()
            if "workerTypeId" in data:
                raise ValueError("演示任务固定使用 Demo")
            description = data.get("description", "")
            if not isinstance(description, str) or len(description) > 12_000:
                raise ValueError("BUG 描述最多 12000 个字符")
            issue = required(data, "issue", 80)
            task_id = app.inputs.accept(Trigger(
                source="demo", source_instance="demo", event_id=required(data, "eventId", 100),
                thread_id=f"demo:{issue}", issue=issue, title=required(data, "title", 200),
                actor_id="owner", content=required(data, "instruction"), description=description,
                criteria_draft=data.get("criteria", ""),
            ))
            app.scheduler.wake()
            self._json(200, {"taskId": task_id})
            return
        match = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)/(reply|follow-up|retry|reconcile|repository-decision|workspace-stop)", path)
        if self.command == "POST" and match:
            task_id, action = match.groups()
            data = self._body(MAX_UPLOAD_BODY) if action in ("reply", "follow-up") else self._body()
            if "workerTypeId" in data:
                raise ValueError("已有任务不能更换 Worker 类型")
            if action == "workspace-stop":
                if not app.workspace_tools:
                    raise ValueError("此后台未启用 Docker 工作区")
                if not any(task["id"] == task_id for task in app.store.tasks()):
                    raise ValueError("找不到这张任务")
                self._json(200, app.workspace_tools.stop_task(task_id))
                return
            if action == "reconcile":
                confirmed = app.service.reconcile(task_id)
                app.scheduler.wake()
                self._json(200, {"taskId": task_id, "confirmed": confirmed})
                return
            if action == "repository-decision":
                app.service.apply_repository_decision(task_id, required(data, "questionId", 128),
                                                      required(data, "decision", 16))
            elif action == "retry":
                task_id = app.service.retry(task_id)
            else:
                question_id = required(data, "questionId", 128) if action == "reply" else None
                event_id = question_id or "follow-up:" + required(data, "eventId", 100)
                uploads = decode_local_images(data.get("images", []))
                if uploads and isinstance(data.get("text"), str) and not data["text"].strip():
                    content = "请查看本次上传的图片。"
                else:
                    content = required(data, "text")
                task_id = app.inputs.accept(Trigger(
                    source="localhost", source_instance="localhost", event_id=event_id,
                    thread_id=f"localhost:{task_id}", issue="", title="", actor_id="owner",
                    content=content, task_id=task_id, reply_to=question_id,
                ), editing=data.get("editing"), uploads=uploads)
            app.scheduler.wake()
            self._json(200, {"taskId": task_id})
            return
        self._json(404, {"error": "没有这个入口"})

    def _dispatch(self) -> None:
        try:
            self._handle()
        except (InvalidRequestBody, ValueError, KeyError) as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except BackendError as exc:
            self._json(HTTPStatus.BAD_GATEWAY, {"error": str(exc)})
        except Exception:
            logging.getLogger(__name__).exception("本地工作台处理请求时发生异常")
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "本地后台处理失败，请核对任务状态"})

    do_GET = _dispatch
    do_POST = _dispatch
