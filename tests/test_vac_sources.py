"""在临时目录验证建模搜索程序及 Docker 参数，不需要启动真实容器。"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sa.execution.docker import DockerExecutor, WorkspaceMount
from sa.execution.source_search import (
    MAX_MATCHES,
    search_source,
    source_context,
    source_digests,
)


class SourceSearchTests(unittest.TestCase):
    """只搜索受测代码，不把搜索文本或路径过滤条件解释成指令。"""

    def setUp(self) -> None:
        """准备含中文标识、重复命中和不属于源码的测试目录。"""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.root = base / "app"
        self.root.mkdir()
        self.source = self.root / "章节.tsx"
        self.source.write_text('import "./feature";\n<Panel testID="chapters.*" />', encoding="utf8")
        self.catalog = Mock()
        self.catalog.get.return_value.python = "python3"
        self.executor = DockerExecutor(base / "state", self.catalog)
        self.mounts = [WorkspaceMount("app", self.root, "read")]

    def test_literal_hits(self) -> None:
        """隐藏目录、生成物、二进制和非源码文件均不会成为命中或复用依据。"""
        for folder in (".git", "node_modules", "build", ".hidden"):
            directory = self.root / folder
            directory.mkdir()
            (directory / "other.js").write_text("chapters.*", encoding="utf8")
        (self.root / "secret.txt").write_text("chapters.*", encoding="utf8")
        (self.root / "binary.ts").write_bytes(b"chapters.*\0")
        (self.root / "invalid.cs").write_bytes(b"\xffchapters.*")
        (self.root / "other.cpp").write_text("chapters_other", encoding="utf8")
        result = search_source(self.root, "chapters.*", "")
        self.assertFalse(result["truncated"])
        self.assertEqual([(m["path"], m["line"]) for m in result["matches"]], [("章节.tsx", 2)])
        self.assertEqual(search_source(self.root, "chapters", ".cpp")["matches"][0]["path"], "other.cpp")
        digest = result["matches"][0]["sha256"]
        outside = self.root.parent / "private.py"
        outside.write_text("chapters.*", encoding="utf8")
        paths = ["章节.tsx", "secret.txt", "binary.ts", "../private.py", ".git/other.js", str(outside)]
        self.assertEqual(source_digests(self.root, paths), {"章节.tsx": digest})
        self.source.write_text("new revision", encoding="utf8")
        self.assertNotEqual(source_digests(self.root, paths)["章节.tsx"], digest)
        self.source.unlink()
        self.assertEqual(source_digests(self.root, paths), {})

    def test_link_escape(self) -> None:
        """仓库中的链接不能读取只读导出以外的文件。"""
        outside = self.root.parent / "external.py"
        outside.write_text("external", encoding="utf8")
        try:
            (self.root / "link.py").symlink_to(outside)
        except OSError:
            # 无符号链接权限的 Windows 也覆盖实际路径越界的分支。
            with patch.object(Path, "resolve", return_value=outside):
                self.assertEqual(source_digests(self.root, ["章节.tsx"]), {})
            return
        self.assertEqual(search_source(self.root, "external", "")["matches"], [])
        self.assertEqual(source_digests(self.root, ["link.py"]), {})

    def test_scan_budget(self) -> None:
        """搜索命中或扫描体积达到上限时明确告知模型缩小范围。"""
        self.source.write_text("testID\n" * (MAX_MATCHES + 1), encoding="utf8")
        result = search_source(self.root, "testID", "")
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["matches"]), MAX_MATCHES)
        with patch("sa.execution.source_search.MAX_SCAN_BYTES", 4):
            self.assertTrue(search_source(self.root, "testID", "")["truncated"])
        with patch("sa.execution.source_search.MAX_FILE_BYTES", 4):
            self.assertEqual(search_source(self.root, "testID", "")["matches"], [])

    def test_context_window(self) -> None:
        """相邻行独立编号，窗口有界，文件摘要变化或路径越界时拒读。"""
        self.source.write_text("\n".join(f"event{i};" for i in range(50)), encoding="utf8")
        hit = search_source(self.root, "event24;", "")["matches"][0]
        anchor = {k: hit[k] for k in ("path", "line", "sha256")}
        window = source_context(self.root, anchor)
        self.assertTrue(window["truncated"])
        self.assertEqual([m["line"] for m in window["matches"]], list(range(13, 38)))
        self.assertEqual(window["matches"][13]["excerpt"], "event25;")
        self.assertEqual(source_context(self.root, {**anchor, "path": "../章节.tsx"})["matches"], [])
        self.source.write_text("changed", encoding="utf8")
        self.assertEqual(source_context(self.root, anchor)["matches"], [])

    def test_container_protocol(self) -> None:
        """用隔离解释器执行实际容器脚本，确认查询只走标准输入，项目模块不被加载。"""
        (self.root / "json.py").write_text("raise RuntimeError('project module')", encoding="utf8")
        programs = []

        def isolated(
            task: str,
            environment: str,
            mounts: list,
            argv: list[str],
            *,
            cwd: str,
            timeout: int,
            _input: str,
        ) -> dict:
            """保持检索协议，仅将容器工作区映射到临时目录。

            Args:
                task: 本次授权尝试。
                environment: 容器运行环境。
                mounts: SA 核准的挂载。
                argv: SA 构造的固定命令。
                cwd: 容器工作目录。
                timeout: 执行时限。
                _input: 经 JSON 编码的只读操作。

            Returns:
                与容器执行器一致的成功回执。
            """
            self.assertEqual(argv[:3], ["python3", "-I", "-c"])
            self.assertEqual((task, environment, mounts, cwd), ("attempt", "default", self.mounts, "/workspace/app"))
            programs.append(argv[3])
            request = json.loads(_input)
            self.assertEqual(request["root"], cwd)
            request["root"] = str(self.root)
            completed = subprocess.run(
                [sys.executable, "-X", "utf8", *argv[1:]],
                cwd=self.root,
                input=json.dumps(request),
                capture_output=True,
                encoding="utf8",
                check=True,
                timeout=timeout,
            )
            return {
                "exitCode": 0,
                "status": "completed",
                "stdout": completed.stdout,
                "truncated": False,
                "containerId": "container",
            }

        self.executor.execute = isolated
        args = ("attempt", "default", self.mounts, "app")
        result = self.executor.search_source(*args, "chapters.*", "章节")
        self.assertEqual(result["matches"][0]["line"], 2)
        self.assertEqual(
            self.executor.source_digests(*args, ["章节.tsx"]), {"章节.tsx": result["matches"][0]["sha256"]}
        )
        self.assertEqual(self.executor.search_source(*args, '$(echo "x")', "")["matches"], [])
        anchor = {k: result["matches"][0][k] for k in ("path", "line", "sha256")}
        window = self.executor.source_context(*args, anchor)
        self.assertEqual([m["line"] for m in window["matches"]], [1, 2])
        self.assertEqual(len(set(programs)), 1)

    def test_mount_permissions(self) -> None:
        """拒绝可写、未授权挂载和不合法的查询，不能启动执行器。"""
        self.executor.execute = Mock()
        write = [WorkspaceMount("app", self.root, "write")]
        for mounts in (write, []):
            with self.subTest(mounts=mounts), self.assertRaises(ValueError):
                self.executor.search_source("attempt", "default", mounts, "app", "testID", "")
            with self.subTest(mounts=mounts), self.assertRaises(ValueError):
                self.executor.source_digests("attempt", "default", mounts, "app", ["章节.tsx"])
            with self.subTest(mounts=mounts), self.assertRaises(ValueError):
                self.executor.source_context("attempt", "default", mounts, "app", {})
        for query in ["", " " * 3, "line\nbreak", "a" * 161]:
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.executor.search_source("attempt", "default", self.mounts, "app", query, "")
        self.executor.execute.assert_not_called()
