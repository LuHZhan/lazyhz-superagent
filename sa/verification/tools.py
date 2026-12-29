"""验证工具只接受当前尝试的能力，不把宿主路径交给角色。"""

import json
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from sqlite3 import Connection, Row
from typing import TYPE_CHECKING, TypedDict, cast

from ..db import verification_dao as dbs
from ..errors import BackendError, FatalToolError
from ..execution.docker import WorkspaceMount
from ..observability import safe_emit
from ..vac.VaCAndroid import AndroidDriver
from ..vac.VaCBindings import DeviceBindings
from ..vac.VaCCompiler import validate_and_bind
from ..vac.VaCEvidenceManager import VaCEvidenceManager
from ..vac.VaCIR import CheckReport, EvidenceRecord, ReportSummary
from ..vac.VaCRuntime import run_check
from ..workers.runtime import WorkerInput
from ..workers.tools import ToolDefinition
from .protocol import PlanStep, StepOutput, check, encode, skills
from .vac_ontology import VaCOntologySnapshot
from .vac_rules import bind_rules, build_result, read_capability

if TYPE_CHECKING:
    from .engine import Verification
    from .workspace import Candidate

REQUEST_TIMEOUT = 90


@contextmanager
def _execution() -> Iterator[None]:
    """将实际操作失败与模型可更正的参数错误分开。

    Yields:
        已完成参数检查的执行范围。

    Raises:
        FatalToolError: 执行期间发生无法在本轮内纠正的业务错误。
    """
    try:
        yield
    except ValueError as error:
        raise FatalToolError(str(error)) from error


class Device:
    """一个安装配置一台专用模拟器，按完整阶段互斥。"""

    def __init__(self, serial: str, server_port: int | None = None) -> None:
        """绑定设备和 ADB 服务。

        Args:
            serial: 已授权的设备序列号。
            server_port: 仓库设备专用 ADB 端口。
        """
        self.serial = serial
        self.adb = ["adb", "-P", str(server_port)] if server_port else ["adb"]
        self.verify = None

    def call(self, name: str, args: dict[str, object], *, timeout: float = 20) -> str | bytes | bool:
        """仅向显式登记的设备发送固定 ADB 命令。

        Args:
            name: 已授权的操作或内部返回键前提检查。
            args: 控制参数，不能指定设备或任意命令。
            timeout: 单次操作剩余可用秒数。

        Returns:
            设备原始回执、截图或返回键前提是否满足。

        Raises:
            ValueError: 未配置设备、调用中断或回执无效。
        """
        check(self.serial, "请检查仓库方案的设备连接")
        if self.verify:
            self.verify()
        commands = {
            "device_status": ["get-state"],
            "device_screenshot": ["exec-out", "screencap", "-p"],
            "device_ui_tree": ["exec-out", "uiautomator", "dump", "/dev/tty"],
            "device_logs": ["logcat", "-d", "-t", "200"],
            "vac_back_ready": ["shell", "dumpsys", "input_method"],
        }
        if name == "device_action":
            action, points = args["action"], args["coordinates"]
            lengths = {"tap": 2, "swipe": 4, "back": 0}
            check(isinstance(action, str) and action in lengths and isinstance(points, list)
                  and len(points) == lengths[action] and all(type(p) is int and 0 <= p <= 16384 for p in points),
                  "仅支持点击、滑动和返回")
            commands[name] = ["shell", "input", *(["keyevent", "4"] if action == "back" else [action, *map(str, points)])]
        try:
            output = subprocess.run([*self.adb, "-s", self.serial, *commands[name]], timeout=min(timeout, 20),
                                    capture_output=True, check=True).stdout
        except subprocess.TimeoutExpired:
            raise ValueError("设备操作超时，禁止重放本次手势") from None
        except (OSError, subprocess.SubprocessError):
            raise ValueError("无法操作已登记的测试设备，请核对 ADB 和设备状态") from None
        if name == "vac_back_ready":
            text = output.decode("utf-8", errors="replace")
            focus = re.search(r"mCurFocusedWindow=[^\n]*?\s([\w.]+)/", text)
            return bool(focus and focus[1] == args["package"] and re.search(r"\bmInputShown=false\b", text))
        if name == "device_screenshot":
            check(output.startswith(b"\x89PNG\r\n\x1a\n") and len(output) < 8_388_608, "设备未返回有效截图")
            return output
        if name == "device_ui_tree":
            check(b"<hierarchy" in output, "设备界面树不可用")
        check(name == "device_action" or output.strip(), "设备未返回可用观察")
        return output.decode("utf-8", errors="replace")


STRING = {"type": "string"}
REPO = {"repository_id": STRING}


class _TestArguments(TypedDict, total=False):
    """按工具定义匹配字段后，各处理分支仍须核对实际取值与权限。"""

    repository_id: str
    path: str
    content: str
    id: str
    offset: int
    screen: str
    argv: list[str]


def definition(name: str, description: str, **fields: dict[str, object]) -> ToolDefinition:
    """声明所有字段均为必填项的验证工具。

    Args:
        name: 注册到当前回合的工具名。
        description: 供模型理解用途的说明。
        fields: 按参数名索引的 JSON Schema。

    Returns:
        不允许传入额外字段的函数工具定义。
    """
    return {"type": "function", "name": name, "description": description, "inputSchema": {
        "type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}}


class TestTools:
    def __init__(
        self, engine: "Verification", job: dbs.VerificationJob, repos: dict[str, "Candidate"],
        config: PlanStep, directory: str, lock: threading.Lock, device: Device | None = None,
    ) -> None:
        """为单次节点尝试绑定工具权限。

        Args:
            engine: 当前验证执行器。
            job: 已领取的节点尝试。
            repos: 已核对的候选仓库。
            config: 冻结的节点配置。
            directory: 隔离导出目录。
            lock: 测试写入与中止共用的锁。
            device: 使用设备工具时必须传入本次已核对版本的专用设备。
        """
        self.engine, self.job, self.repos, self.config = engine, job, repos, config
        self.task_id, self.attempt = job["task_id"], job["id"]
        self.permissions = {r["id"]: r["permissions"] for r in json.loads(job["input_json"])["repositories"]}
        self.executor = engine.workspace.executor
        self.directory = Path(directory).resolve()
        self.exported = set()
        self.lock, self.finished = lock, False
        self.execution_error: str | None = None
        self.device_lock = threading.Lock()
        if config["role"] == "real_test" or config.get("tools"):
            check(device is not None and device.serial, "VaC 测试和设备观察需要仓库方案提供已核对版本的设备")
        self.device = device
        self.serial = device.serial if device else None
        self.criteria = {c["id"]: c["description"] for c in json.loads(job["input_json"])["acceptance_criteria"]}
        self.ontology: VaCOntologySnapshot | None = None

    def definitions(self, task: WorkerInput) -> list[ToolDefinition]:
        """发布当前会话可直接调用的工具，设备手势仅供 VaC 驱动使用。

        Args:
            task: 当前会话任务。

        Returns:
            可用工具及本次允许的参数结构。
        """
        offset = {"type": "integer", "minimum": 0}
        result = [
            definition("test_read", "读取受测文件，offset 从 0 开始", **REPO, path=STRING, offset=offset),
            definition("artifact_read", "读取本次回执、开发交接或上游明确交接的材料", id=STRING, offset=offset),
        ]
        if self.config["role"] == "real_test":
            result.append(definition("vac_capability_read", "传 index 查 VaC 索引，传能力 ID 查单项说明", id=STRING))
            if self.ontology:
                result.append(definition("vac_ontology_read", "查本次本体页面，传空串查验收范围和缺口", screen=STRING))
            return result
        if self.config["execute"]:
            result.append(definition("test_exec", "只读仓库内执行测试。临时文件放 /tmp。用返回的 id 举证。",
                                     **REPO, argv={"type": "array", "items": STRING}))
        if any(p["write_paths"] for p in self.permissions.values()):
            result.append(definition("test_write_tool", "提交单个白名单内的测试文件全文。提交后须重新执行测试。",
                                     **REPO, path=STRING, content=STRING))
        for name in self.config.get("tools", []):
            # Skill 保留底层手势授权。call() 也按此清单拒绝直接提交的手势。
            if name == "device_action":
                continue
            result.append(definition(name, "读取专用设备实际状态并保存原始记录"))

        return result

    def _active(self, db: Connection) -> tuple[Row, Row]:
        return self.engine.bound(db, self.task_id, self.attempt, "running")

    def _read(self, key: str, offset: int) -> dict[str, object]:
        """在当前尝试授权范围内读取图片或一页文本。

        Args:
            key: 需核对交接权限的材料编号。
            offset: 文本读取的起始字符位置。

        Returns:
            图片内容或文本片段及摘要信息。

        Raises:
            ValueError: 偏移无效、尝试已结束或未授权。
        """
        check(type(offset) is int and offset >= 0 and isinstance(key, str), "材料编号或偏移无效")
        with self.engine.store.transaction() as db:
            run, _ = self._active(db)
            row = dbs.read_handoff(db, self.task_id, run, key, self.attempt)
            check(row, "未授权读取此材料")
            if row["mime_type"] == "image/png":
                return {"id": key, "image": row["content"]}
            text = row["content"].decode()
            return {"id": key, "text": text[offset:offset+12000], "length": len(text), "summary": row["summary"],
                    "summary_error": row["summary_error"]}

    def _mounts(self, environment: str) -> list[WorkspaceMount]:
        """只导出当前环境获准使用的仓库，同一版本重复使用已导出的目录。

        Args:
            environment: 本次命令的执行环境。

        Returns:
            导出目录对应的只读挂载。
        """
        result = []
        for key, repo in self.repos.items():
            if key not in self.permissions or (self.config.get("environment") or repo.environment) != environment:
                continue
            path = self.directory / key
            if key not in self.exported:
                repo.export(path)
                self.exported.add(key)
            result.append(WorkspaceMount(key, path, "read"))
        return result

    def _write(self, key: str, args: _TestArguments, run: Row) -> dict[str, object]:
        """串行提交测试文件，先停止旧版本执行，提交后使旧导出失效。

        Args:
            key: 受测仓库编号。
            args: 已校验的测试路径与文件全文。
            run: 带有当前受测提交的运行记录。

        Returns:
            新提交编号及重新执行测试的提示。

        Raises:
            ValueError: 尝试、路径授权或受测版本已经变化。
            FatalToolError: 测试文件提交失败。
        """
        with self.lock:
            with self.engine.store.transaction() as db:
                self._active(db)
            commits = json.loads(run["repo_commits_json"])
            repo = self.repos[key]
            check(self.permissions[key]["write_paths"] and list(repo.patterns) == self.permissions[key]["write_paths"],
                  "本仓库没有测试文件写入权限")
            self.executor.stop_task(self.attempt)
            commits[key] = repo.write_test(args["path"], args["content"], commits[key])
            self.exported.discard(key)
            with self.engine.store.transaction() as db:
                self._active(db)
                dbs.advance_version(db, commits, run)
            return {"commit_id": commits[key], "notice": "请按新版本重新执行测试"}

    def _check_device(self, run: Row) -> None:
        """核对实际使用时的尝试、版本、设备和仍有效的本地授权。

        Args:
            run: 调用开始时绑定的验证运行。

        Raises:
            ValueError: 尝试结束、授权撤销或设备与版本已变化。
        """
        check(self.engine.verify_version(self.task_id, run) == self.repos, "仓库权限已变化")
        if self.config.get("skill"):
            live = skills(self.engine.root).get(self.config["skill"])
            check(live and live["enabled"] and self.config["role"] in live["roles"]
                  and live["tools"] == self.config["tools"]
                  and (self.config["role"] != "real_test" or live.get("vac") == self.config["vac"]),
                  "测试节点的设备授权已变化")
        # Git 和 Skill 读取可能耗时，实际发令前再核对取消状态。
        with self.engine.store.transaction() as db:
            active, _ = self._active(db)
            check(active["repo_commits_json"] == run["repo_commits_json"], "受测版本已改变")
        check(not self.engine.closed and not self.finished and not self.execution_error
              and self.serial == self.device.serial, "设备核验已停止或设备已变更")

    def check_ontology_access(self) -> None:
        """确认还在建模阶段，且授权、版本和设备仍与当前尝试一致。

        Raises:
            ValueError: 当前节点无权继续建模或读取历史定义。
        """
        key = self.config["repository_id"]
        check(self.config.get("ontology") and self.permissions.get(key, {}).get("read")
              and self.ontology is None, "当前不能进行源码建模")
        with self.engine.store.transaction() as db:
            run, _ = self._active(db)
        self._check_device(run)

    @contextmanager
    def source_mounts(self) -> Iterator[tuple[str, list[WorkspaceMount]]]:
        """只向建模阶段提供当前仓库的只读导出，检索前后均复核授权。

        Yields:
            当前受测仓库的环境和只读挂载。
        """
        try:
            self.check_ontology_access()
            key = self.config["repository_id"]
            environment = self.repos[key].environment
            mounts = [mount for mount in self._mounts(environment) if mount.repository_id == key]
            yield environment, mounts
            self.check_ontology_access()
        except (BackendError, OSError, ValueError) as error:
            self.execution_error = str(error)
            raise FatalToolError(self.execution_error) from error

    def observe_ontology(self) -> str:
        """由 SA 在建模与测试之间读取一次当前界面，模型没有设备工具。

        Returns:
            本次设备的界面树，仅用于定位校验。
        """
        with self.engine.store.transaction() as db:
            run, _ = self._active(db)
        with self.device_lock, _execution():
            self._check_device(run)
            xml = self.device.call("device_ui_tree", {})
            check(isinstance(xml, str), "本体观测需要界面树")
            return xml

    def run_rules(self, payload: dict[str, object]) -> StepOutput:
        """由 SA 在生成会话结束后调用，整批预检通过后顺序执行。

        Args:
            payload: Tester 交回的全部检查，或不能执行检查的原因。

        Returns:
            本次 VaC 核验的节点结论，未生成检查时为待定。

        Raises:
            ValueError: 规则与本体、授权或当前验收项不符。
            FatalToolError: 设备执行中断，不能直接重放手势。
        """
        check(self.config["role"] == "real_test" and not self.finished, "当前节点不能执行 VaC")
        rules = bind_rules(payload, self.config, list(self.criteria), self.ontology)
        with self.engine.store.transaction() as db:
            run, _ = self._active(db)
            if not rules:
                reason = payload["reason"]
                ref = dbs.save_artifact(db, run, self.attempt, "rule_gap", reason, tool="rule_generation")
                return {"result": "inconclusive", "description": "未生成可执行的 VaC 规则", "summary": reason,
                        "evidence": [], "artifacts": [ref], "uncovered": list(self.criteria),
                        "uncertainty": {"reason": reason, "references": [ref],
                                        "resume_condition": "补充控件标识或必要的测试前提后重新验证"}}
        checks = [self._prepare_vac(run, *rule) for rule in rules]
        with self.device_lock:
            return build_result([execute() for execute in checks], self.criteria)

    def _prepare_vac(
        self, run: Row, criterion_id: str, config: DeviceBindings, request: dict[str, object],
    ) -> Callable[[], ReportSummary]:
        """为一项检查创建独立驱动，先校验，调用返回的函数时才访问设备。

        Args:
            run: 已绑定的受测版本与运行。
            criterion_id: 本次拟核验的已确认验收项。
            config: SA 绑定的应用、动作权限与目标。
            request: AI 编写的行为与预期。

        Returns:
            执行本项核验并返回报告的函数。

        Raises:
            ValueError: 请求未通过参数校验。
            FatalToolError: 设备执行中断，已开始的设备调用不得重放。
        """
        deadline = 0.0

        def check_active() -> None:
            """每次实际操作前检查中止、授权和总时限。"""
            with _execution():
                self._check_device(run)
            if time.monotonic() >= deadline:
                raise FatalToolError("VaC 核验超时")

        def call(name: str, args: dict[str, object]) -> str | bool:
            """限制单次 ADB 命令不能超过本次剩余时间。

            Args:
                name: 驱动选择的设备能力。
                args: 已校验的调用参数。

            Returns:
                回执或返回键前提判定。
            """
            return self.device.call(name, args, timeout=deadline - time.monotonic())

        def write(kind: str, data: EvidenceRecord | CheckReport, key: str | None) -> str:
            """逐条保存依据，取消后仍保留已发出操作的原始回执。

            Args:
                kind: 记录类型。
                data: 结构化记录。
                key: 预分配的报告编号，原始记录由存储层编号。

            Returns:
                已持久化的材料编号。
            """
            with self.engine.store.transaction() as db:
                if kind in ("vac_request", "vac_report"):
                    self._active(db)
                if kind == "vac_request":
                    data["data"]["bindings"] = config
                    if link:
                        data["data"]["ontology"] = link
                return dbs.save_artifact(db, run, self.attempt, kind, encode(data), key=key,
                                         tool="vac_device" if kind == "vac_report" else "vac_evidence",
                                         mime="application/json")

        evidence = VaCEvidenceManager(criterion_id, write)
        driver = AndroidDriver(config, call, check_active, evidence)
        plan = validate_and_bind(request, driver)
        link = self.ontology.validate_plan(criterion_id, plan) if self.ontology else None

        def execute() -> ReportSummary:
            """按本次检查的独立时限执行，已发出的手势不重放。

            Returns:
                已保存的验收项核验摘要。

            Raises:
                FatalToolError: 已产生证据后发生执行故障，必须停止当前回合。
            """
            nonlocal deadline
            deadline = time.monotonic() + REQUEST_TIMEOUT
            try:
                report = run_check(plan, driver, evidence)
            except (ValueError, BackendError, OSError) as error:
                if evidence.references:
                    evidence.save("error", {"reason": str(error)})
                    raise FatalToolError(str(error)) from error
                raise
            safe_emit(self.engine.service.trace, "verification.vac.report", task_id=self.task_id, run_id=run["id"],
                      data={"attemptId": self.attempt, "repositoryId": self.config.get("repository_id"),
                            "criterionId": criterion_id, "reportId": report["report_id"], "status": report["result"]})
            return report

        return execute

    def call(
        self, task: WorkerInput, name: str, arguments: dict[str, object], call_id: str,
    ) -> dict[str, object]:
        """在绑定身份下分派工具，整份 VaC 请求与普通设备操作互斥。

        Args:
            task: 当前会话任务。
            name: 已注册工具名。
            arguments: 模型提交的参数。
            call_id: 本回合的调用编号。

        Returns:
            回执或已保存的核验结果。

        Raises:
            ValueError: 工具请求无效或越权。
            FatalToolError: 设备或命令执行故障，本次验证不能继续。
        """
        if self.execution_error:
            raise FatalToolError(self.execution_error)
        try:
            return self._dispatch(task, name, arguments, call_id)
        except (BackendError, OSError) as error:
            self.execution_error = str(error)
            if isinstance(error, FatalToolError):
                raise
            raise FatalToolError(self.execution_error) from error

    def _dispatch(
        self, task: WorkerInput, name: str, arguments: dict[str, object], call_id: str,
    ) -> dict[str, object]:
        """验证工具名和调用身份，按角色允许的能力分派请求。

        Args:
            task: 本次 Worker 的任务上下文。
            name: 已注册的工具名。
            arguments: 当前工具接收的参数。
            call_id: 记录命令回执的调用编号。

        Returns:
            当前尝试可见的材料、查询结果或执行回执。
        """
        check(not self.finished and task.get("assignmentId") == self.attempt, "工具尝试已结束")
        schema = next((d["inputSchema"] for d in self.definitions(task) if d["name"] == name), None)
        check(schema and isinstance(arguments, dict) and set(arguments) == set(schema["required"]), "未授权工具或参数无效")
        args = cast(_TestArguments, arguments)
        with self.engine.store.transaction() as db:
            run, _ = self._active(db)
        if name == "artifact_read":
            return self._read(args["id"], args["offset"])
        if name == "vac_capability_read":
            return {"content": read_capability(args["id"], self.config.get("vac"))}
        if name == "vac_ontology_read" and self.ontology:
            self._check_device(run)
            return self.ontology.read(args["screen"])
        success, mime, kind = True, "text/plain; charset=utf-8", "tool_call"
        if name.startswith("device_"):
            with self.device_lock, _execution():
                self._check_device(run)
                result = self.device.call(name, arguments)
            if isinstance(result, bytes):
                kind, mime, content = "screenshot", "image/png", result
            else:
                content = result
        else:
            with _execution():
                check(self.engine.verify_version(self.task_id, run) == self.repos, "仓库权限已变化")
            key = args["repository_id"]
            check(isinstance(key, str) and key in self.permissions, "仓库不可用")
            if name == "test_write_tool":
                return self._write(key, args, run)
            env = self.config.get("environment") or self.repos[key].environment
            with _execution():
                mounts = self._mounts(env)
            if name == "test_read":
                return self._read_test_file(key, args, env, mounts)
            result = self.executor.execute(self.attempt, env, mounts, args["argv"], cwd=f"/workspace/{key}",
                                           timeout=300, report=True)
            if result["status"] == "timed_out":
                raise FatalToolError("测试命令超时")
            if result["status"] not in ("completed", "failed") or result["truncated"]:
                raise FatalToolError("命令中断或报告超出存储限制")
            kind, success = "report", result["exitCode"] == 0
            content = encode({"call_id": call_id, "arguments": arguments, "result": result})
        return self._save_receipt(run, name, kind, content, success, mime)

    def _read_test_file(
        self, key: str, args: _TestArguments, environment: str, mounts: list[WorkspaceMount],
    ) -> dict[str, object]:
        """读取受测文件。自定义节点可将读取结果作为证据，需单独存档。

        Args:
            key: 已授权的仓库。
            args: 本次读取的路径和偏移。
            environment: 当前容器环境。
            mounts: 已导出的仓库目录。

        Returns:
            文件内容及自定义节点可引用的记录 ID。
        """
        result = self.executor.read_file(self.attempt, environment, mounts, key, args["path"], args["offset"])
        if self.config["role"] != "custom":
            return result
        with self.engine.store.transaction() as db:
            active, _ = self._active(db)
            ref = dbs.save_artifact(db, active, self.attempt, "tool_call",
                                    encode({"arguments": args, "result": result}), tool="test_read")
        return result | {"id": ref}

    def _save_receipt(
        self, run: Row, name: str, kind: str, content: str | bytes, success: bool, mime: str,
    ) -> dict[str, object]:
        """确认受测提交未变化后保存原始回执，长文本在事务提交后生成摘要。

        Args:
            run: 工具启动前读取的运行记录。
            name: 发起操作的工具名。
            kind: 截图、测试报告或普通工具记录。
            content: 原始图片或文本。
            success: 本次调用是否成功。
            mime: 原始记录的媒体类型。

        Returns:
            引用编号与可返回的图片、文本或摘要。
        """
        with self.engine.store.transaction() as db:
            active, _ = self._active(db)
            check(run["repo_commits_json"] == active["repo_commits_json"], "版本已变化，回执无效")
            key = dbs.save_artifact(db, run, self.attempt, kind, content, tool=name, success=success, mime=mime)
        if kind == "screenshot":
            return {"id": key, "image": content}
        if len(content) > 12000:
            return self.engine.summarize(self.task_id, self.attempt, key, content) | {"success": success}
        return {"id": key, "success": success, "output": content, "length": len(content)}

    def close(self) -> None:
        """阻止后续调用，等待正在执行的设备命令退出后再释放节点资源。"""
        self.finished = True
        with self.device_lock:
            pass
        if self.exported:
            self.executor.stop_task(self.attempt)
