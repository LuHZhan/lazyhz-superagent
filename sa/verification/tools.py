"""验证工具只接受当前尝试的能力，不把宿主路径交给角色。"""

import json
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from sqlite3 import Row
from typing import TYPE_CHECKING

from ..db import verification_dao as dbs
from ..errors import BackendError, FatalToolError
from ..execution.docker import WorkspaceMount
from ..observability import safe_emit
from ..vac.VaCAndroid import AndroidDriver
from ..vac.VaCCompiler import validate_and_bind
from ..vac.VaCEvidenceManager import VaCEvidenceManager
from ..vac.VaCRuntime import run_check
from .protocol import check, encode, skills
from .vac_ontology import VaCOntologySnapshot
from .vac_rules import bind_rules, build_result, read_capability

if TYPE_CHECKING:
    from .engine import Verification

REQUEST_TIMEOUT = 90


@contextmanager
def _execution():
    """把实际操作失败与模型可以改正的参数错误分开。"""
    try:
        yield
    except ValueError as error:
        raise FatalToolError(str(error)) from error


class Device:
    """一个安装配置一台专用模拟器，按完整阶段互斥。"""

    def __init__(self, serial, server_port=None):
        """绑定设备和 ADB 服务。

        Args:
            serial: 已授权的设备序列号。
            server_port: 仓库设备专用 ADB 端口。
        """
        self.serial = serial
        self.adb = ["adb", "-P", str(server_port)] if server_port else ["adb"]
        self.verify = None

    def call(self, name: str, args: dict, *, timeout: float = 20) -> str | bytes | bool:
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


def definition(name, description, **fields):
    return {"type": "function", "name": name, "description": description, "inputSchema": {
        "type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}}


class TestTools:
    def __init__(self, engine: "Verification", job: dict, repos: dict, config: dict, directory: str,
                 lock: threading.Lock, device: Device | None = None):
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

    def definitions(self, task: dict) -> list[dict]:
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

    def _active(self, db):
        return self.engine.bound(db, self.task_id, self.attempt, "running")

    def _read(self, key, offset):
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

    def _mounts(self, environment):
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

    def _write(self, key, args, run):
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

    def run_rules(self, payload: dict) -> dict:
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

    def _prepare_vac(self, run: Row, criterion_id: str, config: dict, request: dict) -> Callable[[], dict]:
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

        def call(name: str, args: dict) -> str | bool:
            """限制单次 ADB 命令不能超过本次剩余时间。

            Args:
                name: 驱动选择的设备能力。
                args: 已校验的调用参数。

            Returns:
                回执或返回键前提判定。
            """
            return self.device.call(name, args, timeout=deadline - time.monotonic())

        def write(kind: str, data: dict, key: str | None) -> str:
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

        def execute() -> dict:
            """按本次检查的独立时限执行，已发出的手势不重放。"""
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

    def call(self, task: dict, name: str, arguments: dict, call_id: str) -> dict:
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

    def _dispatch(self, task: dict, name: str, arguments: dict, call_id: str) -> dict:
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
        with self.engine.store.transaction() as db:
            run, _ = self._active(db)
        if name == "artifact_read":
            return self._read(arguments["id"], arguments["offset"])
        if name == "vac_capability_read":
            return {"content": read_capability(arguments["id"], self.config.get("vac"))}
        if name == "vac_ontology_read" and self.ontology:
            self._check_device(run)
            return self.ontology.read(arguments["screen"])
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
            key = arguments["repository_id"]
            check(isinstance(key, str) and key in self.permissions, "仓库不可用")
            if name == "test_write_tool":
                return self._write(key, arguments, run)
            env = self.config.get("environment") or self.repos[key].environment
            with _execution():
                mounts = self._mounts(env)
            if name == "test_read":
                result = self.executor.read_file(self.attempt, env, mounts, key, arguments["path"], arguments["offset"])
                if self.config["role"] == "custom":
                    with self.engine.store.transaction() as db:
                        active, _ = self._active(db)
                        ref = dbs.save_artifact(db, active, self.attempt, "tool_call",
                                           encode({"arguments": arguments, "result": result}), tool=name)
                    return result | {"id": ref}
                return result
            result = self.executor.execute(self.attempt, env, mounts, arguments["argv"], cwd=f"/workspace/{key}",
                                           timeout=300, report=True)
            if result["status"] == "timed_out":
                raise FatalToolError("测试命令超时")
            if result["status"] not in ("completed", "failed") or result["truncated"]:
                raise FatalToolError("命令中断或报告超出存储限制")
            kind, success = "report", result["exitCode"] == 0
            content = encode({"call_id": call_id, "arguments": arguments, "result": result})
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
