"""仅监听本机回环地址的工作台 HTTP 接口。"""

import json
import logging
import re
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from .db.task_dao import TaskDAO
from .errors import BackendError
from .sources.trigger import Trigger
from .tasks.materials import MAX_UPLOAD_BODY, decode_local_images

if TYPE_CHECKING:
    from .app import Application

ASSETS = {
    "/verification": ("verification.html", "text/html; charset=utf-8"),
    "/verification.js": ("verification.js", "text/javascript; charset=utf-8"),
    "/verification-knowledge.js": ("verification-knowledge.js", "text/javascript; charset=utf-8"),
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
    """请求正文的 JSON 根节点类型无效。"""


def required(data: dict[str, object], field: str, limit: int = 12_000) -> str:
    """读取必填文本并去掉首尾空白。

    Args:
        data: 已解析的请求对象。
        field: 需要读取的字段名。
        limit: 去除空白前允许的最大字符数。

    Returns:
        非空的字段正文。

    Raises:
        ValueError: 字段缺失、为空、类型无效或过长。
    """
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

    def __init__(self, app: "Application", port: int) -> None:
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

    def log_message(self, format: str, *args: object) -> None:
        # 禁用默认访问日志，避免查询参数和请求头中的任务信息进入终端。
        pass

    def _response(self, status: int, data: bytes, mime: str) -> None:
        """写入工作台响应，禁止缓存任务数据并限制浏览器加载外部资源。

        Args:
            status: HTTP 状态码。
            data: 已经编码的完整响应。
            mime: 响应的媒体类型及可选字符集。
        """
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' blob:; object-src 'none'; frame-ancestors 'none'",
        )
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status: int, obj: object) -> None:
        self._response(status, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _body(self, limit: int = 100_000) -> dict[str, object]:
        """只接受有明确长度的 UTF-8 JSON 对象。

        Args:
            limit: 当前接口允许读取的最大字节数。

        Returns:
            解析后的请求对象。

        Raises:
            ValueError: 传输方式、类型、长度或编码不符合要求。
            InvalidRequestBody: JSON 根节点不是对象。
        """
        if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
            raise ValueError("请提交 application/json 格式的请求")
        size = int(self.headers.get("Content-Length") or "0")
        if not 0 < size <= limit:
            raise ValueError("请求正文大小无效")
        data = json.loads(self.rfile.read(size).decode("utf-8"))
        if not isinstance(data, dict):
            raise InvalidRequestBody("请求正文应为 JSON 对象")
        return data

    def _verification(self, task_id: str, action: str) -> None:
        """读取或更新单个任务的验收项和验证记录。

        Args:
            task_id: 工作台选中的任务。
            action: 验收项或验证操作的路径后缀。
        """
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
        elif action == "verification/ontology/domains":
            if data.keys() != {"domains", "previous"}:
                raise InvalidRequestBody("初始化领域需要领域名称和对应的基线版本")
            engine.initialize_domains(task_id, data["domains"], data["previous"])
        elif action == "verification/ontology":
            if (
                not {"repository_id", "domains", "previous"}
                <= data.keys()
                <= {
                    "repository_id",
                    "domains",
                    "previous",
                    "focus",
                }
            ):
                raise InvalidRequestBody("维护知识需要仓库、领域和基线版本")
            engine.maintain_ontology(
                task_id, data["repository_id"], data["domains"], data["previous"], data.get("focus", "")
            )
        elif action == "verification/start":
            engine.start(
                task_id,
                data.get("revision"),
                data.get("planRevision"),
                data.get("commits"),
                clarify_run_id=data.get("clarifyRunId"),
                clarification=data.get("clarification", ""),
                knowledge_versions=data.get("knowledgeVersions"),
            )
        elif action == "verification/cancel":
            engine.cancel(task_id, required(data, "runId"))
        elif step := re.fullmatch(r"verification/steps/([\w.:-]+)/human-submit", action):
            engine.step_action(task_id, step[1], "human-submit", data)
        else:
            raise ValueError("未知验证操作")
        app.scheduler.wake()
        self._json(200, engine.view(task_id))

    def _handle(self) -> None:
        """先校验本地访问，再按资源和方法分派请求。静态资源只校验 Host。"""
        if self.headers.get("Host") != self.server.origin.removeprefix("http://"):
            self._json(403, {"error": "需要本地访问"})
            return
        path = urlsplit(self.path).path
        if self.command == "GET" and path in ASSETS:
            name, mime = ASSETS[path]
            self._response(200, (self.server.assets / name).read_bytes(), mime)
            return
        if self.command == "GET" and path in TRACE_ASSETS:
            assets = self.server.app.trace.assets_path()
            if assets is None:
                self._json(404, {"error": "Trace 扩展未启用或未安装"})
                return
            name, mime = TRACE_ASSETS[path]
            self._response(200, (assets / name).read_bytes(), mime)
            return
        if self.headers.get("Origin", self.server.origin) != self.server.origin:
            self._json(403, {"error": "仅允许从本地工作台访问"})
            return
        if path.startswith("/api/verification/"):
            self._verification_resources(path)
            return
        inspection = re.fullmatch(r"/api/tasks/([\w-]+)/(acceptance-criteria|verification(?:/.*)?)", path)
        if inspection:
            self._verification(*inspection.groups())
        elif self.command == "GET":
            self._get(path)
        elif self.command == "POST":
            self._post(path)
        else:
            self._json(404, {"error": "没有这个入口"})

    def _verification_resources(self, path: str) -> None:
        """处理跨任务的验证资源，演示模式只开放 Skill 列表。

        Args:
            path: 已去除查询参数的请求路径。
        """
        app = self.server.app
        if self.command == "GET" and path == "/api/verification/skills":
            self._json(200, {"skills": app.service.verification.list_skills()})
            return
        if app.mode not in ("live", "worker"):
            self._json(404, {"error": "没有这个入口"})
            return
        if path == "/api/verification/skills/preview" and self.command == "POST":
            self._json(200, app.service.verification.plans.preview_skill(self._body()))
        elif path == "/api/verification/resources" and self.command == "POST":
            self._json(200, app.service.verification.plans.save_resource(self._body()))
        elif path == "/api/verification/plans":
            plans = app.service.verification.plans
            if self.command == "GET":
                self._json(200, plans.inventory())
            else:
                self._json(200, plans.save_form(self._body()))
        else:
            self._json(404, {"error": "没有这个入口"})

    def _get(self, path: str) -> None:
        """返回工作台状态、任务附件或 Trace。

        Args:
            path: 已去除查询参数的请求路径。
        """
        app = self.server.app
        if path == "/api/state":
            self._json(200, app.snapshot())
            return
        attachment_match = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)/attachments/([a-zA-Z0-9_-]+)", path)
        if attachment_match:
            material = app.service.materials.read(*attachment_match.groups())
            if material is None:
                self._json(404, {"error": "附件不存在或尚未读取"})
                return
            mime, content = material
            self._response(200, content, mime)
            return
        trace_match = re.fullmatch(r"/api/tasks/([a-zA-Z0-9_-]+)/trace", path)
        if trace_match:
            self._task_trace(trace_match[1])
            return
        self._json(404, {"error": "没有这个入口"})

    def _task_trace(self, task_id: str) -> None:
        """将草稿别名解析为当前任务，合并查询关联的 Trace。

        Args:
            task_id: 工作台传入的任务 ID 或草稿别名。

        Raises:
            ValueError: 分页参数无效。
        """
        app = self.server.app
        if not app.trace.health()["enabled"]:
            self._json(404, {"error": "Trace 扩展未启用或未安装"})
            return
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

    def _post(self, path: str) -> None:
        """按运行模式分派任务写入和 Router 设置请求。

        Args:
            path: 已去除查询参数的请求路径。
        """
        app = self.server.app
        if path == "/api/worker-types/reload" and app.mode in ("worker", "live"):
            if self._body():
                raise ValueError("重载 Worker 类型不接受参数")
            self._json(200, app.reload_worker_types())
            return
        if path == "/api/settings/router" and app.mode == "live":
            thinking = self._body().get("thinking")
            if thinking is not True and thinking is not False:
                raise ValueError("Router 深度思考设置应为布尔值")
            app.store.set_router_thinking(thinking)
            self._json(200, {"thinking": thinking})
            return
        approval = re.fullmatch(r"/api/coding/defects/([0-9]{1,18})/approve", path)
        if approval and app.source and app.source.inbox:
            self._approve_defect(approval[1])
            return
        if path == "/api/tasks" and app.mode in ("worker", "live"):
            self._create_local_task()
            return
        if path == "/api/demo" and app.mode == "demo":
            self._create_demo_task()
            return
        match = re.fullmatch(
            r"/api/tasks/([a-zA-Z0-9_-]+)/(reply|follow-up|retry|reconcile|repository-decision|workspace-stop)",
            path,
        )
        if match:
            self._task_action(*match.groups())
            return
        self._json(404, {"error": "没有这个入口"})

    def _approve_defect(self, issue_id: str) -> None:
        """校验工作区和合并方式，批准收件箱缺陷后唤醒调度器。

        Args:
            issue_id: CODING 缺陷编号。

        Raises:
            ValueError: 输入或当前后台支持的交付方式不符合要求。
        """
        app = self.server.app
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
        criteria = {}
        if data.get("criteria"):
            criteria["criteria_draft"] = required(data, "criteria")
        task_id = app.source.approve(
            issue_id,
            draft_id,
            required(data, "instruction"),
            workspace_kind=workspace,
            merge_mode=merge,
            worker_type_id=worker_type_id,
            **criteria,
        )
        app.scheduler.wake()
        self._json(200, {"taskId": task_id})

    def _create_local_task(self) -> None:
        """从工作台表单创建独立的本地任务。"""
        app = self.server.app
        data = self._body()
        worker_type_id = _creation_worker_type(data, {"eventId", "project", "title", "description"})
        description = data.get("description", "")
        if not isinstance(description, str) or len(description) > 12_000:
            raise ValueError("任务描述最多 12000 个字符")
        task_id = app.create_local_task(
            event_id=required(data, "eventId", 100),
            project=required(data, "project", 200),
            title=required(data, "title", 200),
            instruction=required(data, "instruction"),
            description=description,
            criteria_draft=data.get("criteria", ""),
            worker_type_id=worker_type_id,
        )
        self._json(200, {"taskId": task_id})

    def _create_demo_task(self) -> None:
        """构建演示缺陷事件并交给统一受理入口。"""
        app = self.server.app
        data = self._body()
        if "workerTypeId" in data:
            raise ValueError("演示任务固定使用 Demo")
        description = data.get("description", "")
        if not isinstance(description, str) or len(description) > 12_000:
            raise ValueError("BUG 描述最多 12000 个字符")
        issue = required(data, "issue", 80)
        task_id = app.inputs.accept(
            Trigger(
                source="demo",
                source_instance="demo",
                event_id=required(data, "eventId", 100),
                thread_id=f"demo:{issue}",
                issue=issue,
                title=required(data, "title", 200),
                actor_id="owner",
                content=required(data, "instruction"),
                description=description,
                criteria_draft=data.get("criteria", ""),
            )
        )
        app.scheduler.wake()
        self._json(200, {"taskId": task_id})

    def _task_action(self, task_id: str, action: str) -> None:
        """处理已有任务的操作，只有答复和追问允许上传图片。

        Args:
            task_id: 当前任务 ID。
            action: 路径匹配过的操作名。

        Raises:
            ValueError: 任务不存在、参数无效或当前后台不支持该操作。
        """
        app = self.server.app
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
            app.service.apply_repository_decision(
                task_id, required(data, "questionId", 128), required(data, "decision", 16)
            )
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
            task_id = app.inputs.accept(
                Trigger(
                    source="localhost",
                    source_instance="localhost",
                    event_id=event_id,
                    thread_id=f"localhost:{task_id}",
                    issue="",
                    title="",
                    actor_id="owner",
                    content=content,
                    task_id=task_id,
                    reply_to=question_id,
                ),
                editing=data.get("editing"),
                uploads=uploads,
            )
        app.scheduler.wake()
        self._json(200, {"taskId": task_id})

    def _dispatch(self) -> None:
        """将输入错误和后端错误映射到 HTTP 响应，内部异常只记录在本机。"""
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
