from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from sa.errors import BackendError
from sa.execution import container_program
from sa.execution.container_files import FILE_PROGRAM
from sa.execution.docker import CommandResult, DockerExecutor, WorkspaceMount
from sa.execution.environments import Environment, EnvironmentCatalog


class FakeDocker:
    """Docker state with inspect reflecting the actual create options."""

    def __init__(self):
        self.calls = []
        self.containers = {}
        self.counter = 0
        self.image = "sha256:" + "a" * 64
        self.exec_result = CommandResult(0, "done\n", "")
        self.exec_input = None

    def run(self, args, **kwargs):
        self.calls.append(args[:])
        if args[:2] == ["image", "inspect"]:
            return CommandResult(0, self.image, "") if self.image else CommandResult(1, "", "No such image")
        if args[:2] == ["container", "inspect"]:
            info = next((v for v in self.containers.values() if args[-1] in (v["Id"], v["Name"])), None)
            return CommandResult(0, json.dumps([info]), "") if info else CommandResult(1, "", "No such container")
        if args[:2] == ["container", "create"]:

            def option(name):
                return args[args.index(name) + 1]

            labels = dict(args[n + 1].split("=", 1) for n, value in enumerate(args) if value == "--label")
            mounts = []
            for n, value in enumerate(args):
                if value != "--mount":
                    continue
                parts = dict((part.split("=", 1) if "=" in part else (part, True)) for part in args[n + 1].split(","))
                mounts.append(
                    {
                        "Type": "bind",
                        "Source": parts["source"],
                        "Destination": parts["target"],
                        "RW": "readonly" not in parts,
                    }
                )
            self.counter += 1
            identifier = f"container{self.counter}"
            info = {
                "Id": identifier,
                "Name": option("--name"),
                "Image": self.image,
                "Config": {"User": option("--user"), "WorkingDir": option("--workdir"), "Labels": labels},
                "HostConfig": {
                    "ReadonlyRootfs": "--read-only" in args,
                    "Privileged": False,
                    "NetworkMode": option("--network"),
                    "IpcMode": option("--ipc"),
                    "PidMode": "",
                    "NanoCpus": int(float(option("--cpus")) * 1_000_000_000),
                    "Memory": int(option("--memory")),
                    "MemorySwap": int(option("--memory-swap")),
                    "PidsLimit": int(option("--pids-limit")),
                    "Init": "--init" in args,
                    "CapDrop": [option("--cap-drop")],
                    "SecurityOpt": [option("--security-opt")],
                    "Tmpfs": {"/tmp": option("--tmpfs")[5:]},
                },
                "Mounts": mounts,
                "State": {"Running": False},
            }
            self.containers[identifier] = info
            return CommandResult(0, identifier, "")
        if args[:2] == ["container", "start"]:
            self.containers[args[-1]]["State"]["Running"] = True
            return CommandResult(0, args[-1], "")
        if args[:2] == ["container", "rm"]:
            self.containers.pop(args[-1], None)
            return CommandResult(0, args[-1], "")
        if args[:2] == ["container", "exec"]:
            self.exec_input = kwargs.get("input_text")
            return self.exec_result
        raise AssertionError(args)


class DockerExecutorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repo = self.root / "frontend"
        self.repo.mkdir()
        self.mounts = [WorkspaceMount("frontend", self.repo, "write")]
        self.catalog = EnvironmentCatalog({"default": Environment("default", "python:3.13-slim")})
        self.fake = FakeDocker()
        self.executor = self.make_executor()

    def make_executor(self):
        executor = DockerExecutor(self.root / "docker-state", self.catalog)
        executor._run = self.fake.run
        return executor

    def execute(self, task="task-a", **kwargs):
        return self.executor.execute(
            task, "default", self.mounts, ["python3", "-c", "print('hello')"], cwd="/workspace/frontend", **kwargs
        )

    def test_reuse_is_task_scoped_and_image_pinned(self):
        first = self.execute()
        self.assertEqual(first["status"], "completed")
        self.assertEqual(first["containerId"], self.execute()["containerId"])
        self.assertNotEqual(first["containerId"], self.execute("task-b")["containerId"])
        creates = [c for c in self.fake.calls if c[:2] == ["container", "create"]]
        self.assertEqual(len(creates), 2)
        self.assertIn(self.fake.image, creates[0])
        self.assertNotIn("python:3.13-slim", creates[0])
        self.assertIn("never", creates[0])
        self.assertNotIn("--privileged", creates[0])

    def test_permissions_are_rechecked_on_recovery_and_changes_rebuild(self):
        first = self.execute()["containerId"]
        self.executor = self.make_executor()
        self.assertEqual(self.execute()["containerId"], first)
        self.mounts = [WorkspaceMount("frontend", self.repo, "read")]
        second = self.execute()["containerId"]
        self.assertNotEqual(second, first)
        self.assertNotIn(first, self.fake.containers)
        self.assertFalse(self.fake.containers[second]["Mounts"][0]["RW"])
        self.fake.containers[second]["HostConfig"]["ReadonlyRootfs"] = False
        third = self.execute()["containerId"]
        self.assertNotEqual(second, third)
        self.assertTrue(self.repo.exists())

    def test_security_mutations_never_reuse_a_container(self):
        for key, value in (
            ("Privileged", True),
            ("NetworkMode", "host"),
            ("PidsLimit", 0),
            ("CapAdd", ["SYS_ADMIN"]),
            ("SecurityOpt", ["seccomp=unconfined"]),
            ("Devices", [{"PathOnHost": "/dev/random"}]),
        ):
            before = self.execute()["containerId"]
            self.fake.containers[before]["HostConfig"][key] = value
            self.assertNotEqual(before, self.execute()["containerId"], key)

    def test_foreign_container_is_not_removed_even_with_tampered_manifest(self):
        identifier = self.execute()["containerId"]
        info = self.fake.containers[identifier]
        info["Config"]["Labels"]["io.lazyhz.sa.owner"] = "foreign-owner"
        with self.assertRaisesRegex(BackendError, "其他容器"):
            self.execute()
        with self.assertRaisesRegex(BackendError, "归属不匹配"):
            self.executor.stop_task("task-a")
        self.assertIn(identifier, self.fake.containers)
        self.assertFalse(any(c[:2] == ["container", "rm"] for c in self.fake.calls))

    def test_missing_image_never_pulls_or_creates(self):
        self.fake.image = None
        with self.assertRaisesRegex(BackendError, "不会自动拉取"):
            self.execute()
        self.assertEqual(len(self.fake.calls), 1)

    def test_timeout_removes_container_and_preserves_workspace(self):
        marker = self.repo / "change.txt"
        marker.write_text("keep", encoding="utf-8")
        self.fake.exec_result = CommandResult(-1, "partial", "", timed_out=True)
        result = self.execute(timeout=1)
        self.assertEqual(result["status"], "timed_out")
        self.assertEqual(self.fake.containers, {})
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_stop_task_does_not_touch_other_tasks(self):
        first = self.execute()["containerId"]
        second = self.execute("task-b")["containerId"]
        result = self.executor.stop_task("task-a")
        self.assertEqual(result["containersStopped"], 1)
        self.assertNotIn(first, self.fake.containers)
        self.assertIn(second, self.fake.containers)

    def test_stop_during_exec_is_reported_as_cancelled(self):
        original = self.fake.run
        entered, proceed = threading.Event(), threading.Event()

        def run(args, **kwargs):
            if args[:2] == ["container", "exec"]:
                entered.set()
                proceed.wait(5)
            return original(args, **kwargs)

        self.executor._run = run
        results = []
        worker = threading.Thread(target=lambda: results.append(self.execute()))
        worker.start()
        self.assertTrue(entered.wait(5))
        self.executor.stop_task("task-a")
        proceed.set()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results[0]["status"], "cancelled")
        self.assertEqual(self.fake.containers, {})

    def test_mounts_and_cwd_fail_closed(self):
        for cwd in ("/workspace/frontend/../other", "/etc", "frontend", "C:\\Users"):
            with self.assertRaises(ValueError):
                self.executor.execute("task-a", "default", self.mounts, ["true"], cwd=cwd)
        protected = [WorkspaceMount("state", self.root / "docker-state", "write")]
        with self.assertRaisesRegex(ValueError, "管理记录"):
            self.executor.ready("task-a", "default", protected)
        with self.assertRaises(ValueError):
            self.executor.ready("task-a", "default", self.mounts * 2)

    def test_file_tools_send_json_and_do_not_execute_host_paths(self):
        self.fake.exec_result = CommandResult(0, json.dumps({"ok": True, "result": {"text": "hello"}}), "")
        result = self.executor.read_file("task-a", "default", self.mounts, "frontend", "src/main.py")
        self.assertEqual(result["text"], "hello")
        data = json.loads(self.fake.exec_input)
        self.assertEqual(data["root"], "/workspace/frontend")
        self.assertEqual(data["path"], "src/main.py")
        command = self.fake.calls[-1]
        self.assertIn(FILE_PROGRAM, command)
        self.assertNotIn(str(self.repo), command)
        self.mounts = [WorkspaceMount("frontend", self.repo, "read")]
        with self.assertRaisesRegex(ValueError, "读取权限"):
            self.executor.apply_patch("task-a", "default", self.mounts, "frontend", "file", "a", "b")

    def test_subprocess_output_is_bounded_and_still_drained(self):
        executor = DockerExecutor(self.root / "runner-state", self.catalog, docker_bin=sys.executable)
        result = executor._run(
            ["-c", "import sys;sys.stdout.write('x'*2000000);sys.stderr.write('y'*2000000)"],
            output_limit=1024,
            timeout=10,
        )
        self.assertEqual(result.code, 0)
        self.assertEqual(len(result.stdout), 1024)
        self.assertEqual(len(result.stderr), 1024)
        self.assertTrue(result.truncated)

    def test_subprocess_drains_stderr_while_writing_input(self) -> None:
        """子进程先写满错误管道再读入参时，双向传输不能相互等待。"""
        executor = DockerExecutor(self.root / "runner-state", self.catalog, docker_bin=sys.executable)
        payload = "测试输入" * 16384
        program = (
            "import sys\n"
            "sys.stderr.buffer.write(b'x' * 262144)\n"
            "sys.stderr.buffer.flush()\n"
            "data = sys.stdin.buffer.read()\n"
            "print(len(data))\n"
        )
        result = executor._run(["-c", program], input_text=payload, timeout=10, output_limit=1024)

        self.assertFalse(result.timed_out)
        self.assertEqual(result.code, 0)
        self.assertEqual(result.stdout.strip(), str(len(payload.encode("utf-8"))))
        self.assertEqual(result.stderr, "x" * 1024)
        self.assertTrue(result.truncated)

    def test_subprocess_timeout_is_observed(self):
        executor = DockerExecutor(self.root / "runner-state", self.catalog, docker_bin=sys.executable)
        result = executor._run(["-c", "import time;time.sleep(10)"], timeout=1)
        self.assertTrue(result.timed_out)

    def test_file_program_rejects_traversal_before_opening_any_path(self):
        for path in ("../secret", "/etc/passwd", ".git/config", "nested/.git/index", "x\\y", "."):
            result = subprocess.run(
                [sys.executable, "-c", FILE_PROGRAM],
                input=json.dumps({"op": "read", "root": "/does-not-exist", "path": path}),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=10,
                check=False,
            )
            self.assertEqual(result.returncode, 2)
            self.assertFalse(json.loads(result.stdout)["ok"])
            self.assertNotIn("O_DIRECTORY", result.stdout)


class FileRequestTests(unittest.TestCase):
    """用替身隔离 Linux 目录描述符，跨平台检查文件协议。"""

    def test_read_offsets_are_character_counts(self) -> None:
        """多字节文本仍按字符分页，且读取后释放父目录。"""
        with (
            patch.object(container_program, "_open_parent", return_value=(12, "note.txt")),
            patch.object(container_program, "_read_text", return_value=("a汉字z", 0o644)),
            patch.object(container_program.os, "close") as close,
        ):
            result = container_program.run(
                {
                    "op": "read",
                    "root": "/workspace/repo",
                    "path": "note.txt",
                    "offset": 1,
                    "limit": 2,
                }
            )
        close.assert_called_once_with(12)
        self.assertEqual(
            result,
            {
                "path": "note.txt",
                "text": "汉字",
                "offset": 1,
                "nextOffset": 3,
                "totalCharacters": 4,
                "truncated": True,
            },
        )

    def test_patch_requires_unique_match_before_publication(self) -> None:
        """替换前检查匹配次数，提交时带上原文和原权限位。"""
        with (
            patch.object(container_program, "_open_parent", return_value=(12, "note.txt")),
            patch.object(container_program, "_read_text", return_value=("word word", 0o100755)),
            patch.object(container_program, "_publish") as publish,
            patch.object(container_program.os, "close") as close,
        ):
            request: container_program.PatchRequest = {
                "op": "patch",
                "root": "/workspace/repo",
                "path": "note.txt",
                "old": "word",
                "new": "done",
            }
            with self.assertRaisesRegex(ValueError, "唯一匹配"):
                container_program.run(request)
            publish.assert_not_called()
            request["old"] = "word word"
            container_program.run(request)
        publish.assert_called_once_with(12, "note.txt", b"done", 0o755, original="word word")
        self.assertEqual(close.call_count, 2)


class EnvironmentCatalogTests(unittest.TestCase):
    def test_example_loads_with_explicit_boundaries(self):
        catalog = EnvironmentCatalog.load(Path(__file__).resolve().parents[1] / "examples" / "environments.toml")
        profile = catalog.get("default")
        self.assertEqual(profile.network, "none")
        self.assertNotEqual(profile.user, "0:0")
        self.assertGreater(profile.memory_mb, 0)

    def test_unsafe_and_unknown_config_values_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "environments.toml"
            for field in ('network="host"', 'user="0:0"', "privileged=true", "cpus=nan", "memory_mb=1"):
                path.write_text('[environments.default]\nimage="python:3.13-slim"\n' + field, encoding="utf-8")
                with self.assertRaises(ValueError, msg=field):
                    EnvironmentCatalog.load(path)


@unittest.skipUnless(os.name == "posix", "容器内文件程序依赖 Linux dir_fd；Windows 由真实 Docker 验证")
class ContainerFileProgramTests(unittest.TestCase):
    def test_atomic_patch_and_symlink_rejection(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)

            def invoke(**values):
                process = subprocess.run(
                    [sys.executable, "-c", FILE_PROGRAM],
                    input=json.dumps(dict(root=temporary, **values)),
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                return json.loads(process.stdout)

            self.assertTrue(invoke(op="patch", path="src/test.txt", old="", new="hello")["ok"])
            self.assertFalse(invoke(op="patch", path="src/test.txt", old="", new="overwrite")["ok"])
            self.assertTrue(invoke(op="patch", path="src/test.txt", old="hello", new="world")["ok"])
            self.assertEqual((root / "src/test.txt").read_text(), "world")
            (root / "link").symlink_to(root / "src", target_is_directory=True)
            self.assertFalse(invoke(op="read", path="link/test.txt", offset=0, limit=100)["ok"])
            self.assertFalse(invoke(op="patch", path="src/test.txt", old="missing", new="bad")["ok"])


if __name__ == "__main__":
    unittest.main()
