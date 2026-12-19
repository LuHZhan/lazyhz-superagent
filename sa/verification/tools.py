"""验证工具只接受当前尝试的能力，不把宿主路径交给角色。"""

import json
import subprocess
import threading
from pathlib import Path

from ..db import verification_dao as dbs
from ..execution.docker import WorkspaceMount
from .protocol import check, encode


class Device:
    """一个安装配置一台专用模拟器，按完整阶段互斥。"""

    def __init__(self, serial):
        self.serial = serial
        self.lock = threading.Lock()

    def call(self, name, args):
        check(self.serial, "未配置专用测试设备 SA_VERIFY_ADB_SERIAL")
        commands = {
            "device_status": ["get-state"],
            "device_screenshot": ["exec-out", "screencap", "-p"],
            "device_ui_tree": ["exec-out", "uiautomator", "dump", "/dev/tty"],
            "device_logs": ["logcat", "-d", "-t", "200"],
        }
        if name == "device_action":
            action, points = args["action"], args["coordinates"]
            lengths = {"tap": 2, "swipe": 4, "back": 0}
            check(isinstance(action, str) and action in lengths and isinstance(points, list)
                  and len(points) == lengths[action] and all(type(p) is int and 0 <= p <= 16384 for p in points),
                  "仅支持点击、滑动和返回")
            commands[name] = ["shell", "input", *(["keyevent", "4"] if action == "back" else [action, *map(str, points)])]
        try:
            output = subprocess.run(["adb", "-s", self.serial, *commands[name]], timeout=20,
                                    capture_output=True, check=True).stdout
        except (OSError, subprocess.SubprocessError):
            raise ValueError("无法操作已登记的测试设备，请核对 ADB 和设备状态") from None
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
    return dict(type="function", name=name, description=description, inputSchema={
        "type": "object", "properties": fields, "required": list(fields), "additionalProperties": False})


class TestTools:
    def __init__(self, engine, job, repos, config, directory, lock):
        self.engine, self.job, self.repos, self.config = engine, job, repos, config
        self.task_id, self.attempt = job["task_id"], job["id"]
        self.permissions = {r["id"]: r["permissions"] for r in json.loads(job["input_json"])["repositories"]}
        self.executor = engine.workspace.executor
        self.directory = Path(directory).resolve()
        self.exported = set()
        self.lock, self.finished = lock, False
        if config.get("tools"):
            check(engine.device.serial, "该 Skill 需要专用设备，请配置 SA_VERIFY_ADB_SERIAL")

    def definitions(self, task):
        offset = {"type": "integer", "minimum": 0}
        result = [
            definition("test_read", "读取受测文件，offset 从 0 开始", **REPO, path=STRING, offset=offset),
            definition("artifact_read", "读取本次回执、开发交接或上游明确交接的材料", id=STRING, offset=offset),
        ]
        if self.config["execute"]:
            result.append(definition("test_exec", "只读仓库内执行测试。临时文件放 /tmp。用返回的 id 举证。",
                                     **REPO, argv={"type": "array", "items": STRING}))
        if any(p["write_paths"] for p in self.permissions.values()):
            result.append(definition("test_write_tool", "提交单个白名单内的测试文件全文。提交后须重新执行测试。",
                                     **REPO, path=STRING, content=STRING))
        for name in self.config.get("tools", []):
            if name == "device_action":
                result.append(definition(name, "tap [x,y]、swipe [x1,y1,x2,y2] 或 back []", action=STRING,
                                         coordinates={"type": "array", "items": {"type": "integer"}}))
            else:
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
            return dict(id=key, text=text[offset:offset+12000], length=len(text), summary=row["summary"],
                        summary_error=row["summary_error"])

    def _mounts(self, environment):
        result = []
        for key, repo in self.repos.items():
            if repo.environment != environment:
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

    def call(self, task, name, arguments, call_id):
        check(not self.finished and task.get("assignmentId") == self.attempt, "工具尝试已结束")
        schema = next((d["inputSchema"] for d in self.definitions(task) if d["name"] == name), None)
        check(schema and isinstance(arguments, dict) and set(arguments) == set(schema["required"]), "未授权工具或参数无效")
        with self.engine.store.transaction() as db:
            run, _ = self._active(db)
        if name == "artifact_read":
            return self._read(arguments["id"], arguments["offset"])
        check(self.engine.verify_version(self.task_id, run) == self.repos, "仓库权限已变化")
        success, mime, kind = True, "text/plain; charset=utf-8", "tool_call"
        if name.startswith("device_"):
            result = self.engine.device.call(name, arguments)
            if isinstance(result, bytes):
                kind, mime, content = "screenshot", "image/png", result
            else:
                content = result
        else:
            key = arguments["repository_id"]
            check(isinstance(key, str) and key in self.repos, "仓库不可用")
            if name == "test_write_tool":
                return self._write(key, arguments, run)
            env = self.repos[key].environment
            mounts = self._mounts(env)
            if name == "test_read":
                result = self.executor.read_file(self.attempt, env, mounts, key, arguments["path"], arguments["offset"])
                if self.config["role"] == "custom":
                    with self.engine.store.transaction() as db:
                        active, _ = self._active(db)
                        ref = dbs.artifact(db, active, self.attempt, "tool_call",
                                           encode(dict(arguments=arguments, result=result)), tool=name)
                    return result | {"id": ref}
                return result
            result = self.executor.execute(self.attempt, env, mounts, arguments["argv"], cwd=f"/workspace/{key}",
                                           timeout=300, report=True)
            check(result["status"] in ("completed", "failed") and not result["truncated"], "命令中断或报告超出存储限制")
            kind, success = "report", result["exitCode"] == 0
            content = encode(dict(call_id=call_id, arguments=arguments, result=result))
        with self.engine.store.transaction() as db:
            active, _ = self._active(db)
            check(run["repo_commits_json"] == active["repo_commits_json"], "版本已变化，回执无效")
            key = dbs.artifact(db, run, self.attempt, kind, content, tool=name, success=success, mime=mime)
        if kind == "screenshot":
            return {"id": key, "image": content}
        if len(content) > 12000:
            return self.engine.summarize(self.task_id, self.attempt, key, content) | {"success": success}
        return {"id": key, "success": success, "output": content, "length": len(content)}

    def close(self):
        self.finished = True
        if self.exported:
            self.executor.stop_task(self.attempt)
