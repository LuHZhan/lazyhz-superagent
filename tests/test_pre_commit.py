"""用临时仓库验证提交钩子，不触碰当前仓库的配置或索引。"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[1] / ".githooks"
RUFF = shutil.which("ruff", path=os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")]))


@unittest.skipUnless(RUFF, "需要项目 dev 依赖 Ruff")
class PreCommitTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env["PATH"] = str(Path(RUFF).parent) + os.pathsep + self.env.get("PATH", "")
        self.git("init", "-q")
        self.git("config", "user.name", "SA tests")
        self.git("config", "user.email", "sa@example.invalid")
        self.git("config", "commit.gpgSign", "false")
        self.git("config", "core.hooksPath", HOOKS.as_posix())
        self.config = self.root / "pyproject.toml"
        self.config.write_text("[tool.ruff.format]\nquote-style = 'single'\n", encoding="utf-8")
        self.git("add", "pyproject.toml")

    def git(self, *args: str, success: bool = True) -> bytes:
        result = subprocess.run(["git", *args], check=False, cwd=self.root, env=self.env, capture_output=True)
        self.assertEqual(result.returncode == 0, success, result.stderr.decode(errors="replace"))
        return result.stdout

    def test_all_python_files_use_staged_config_and_leave_other_edits_alone(self) -> None:
        folder = self.root / "有 空格"
        folder.mkdir()
        source = folder / "old.py"
        source.write_bytes(b'x="before"\n')
        note = self.root / "note.md"
        note.write_bytes(b"before\n")
        self.git("add", "--", "有 空格/old.py", "note.md")
        self.git("-c", "core.hooksPath=unused", "commit", "-qm", "initial fixture")
        note.write_bytes(b"local edits\n")
        self.config.write_bytes(b'[tool.ruff.format]\nquote-style = "double"\n')
        (self.root / "new.py").write_bytes(b'y="new"\n')
        (self.root / "local.py").write_bytes(b"z=  3\n")
        self.git("add", "new.py")
        self.git("commit", "-qm", "format")
        self.assertEqual(self.git("show", "HEAD:有 空格/old.py"), b"x = 'before'\n")
        self.assertEqual(self.git("show", "HEAD:new.py"), b"y = 'new'\n")
        self.assertEqual(self.git("show", "HEAD:note.md"), b"before\n")
        self.assertEqual(note.read_bytes(), b"local edits\n")
        self.assertEqual((self.root / "local.py").read_bytes(), b"z=  3\n")
        self.assertFalse(self.git("diff", "--", "*.py"))

    def test_partial_staging_blocks_the_entire_patch_without_overwriting_edits(self) -> None:
        first, second = self.root / "a.py", self.root / "b.py"
        first.write_bytes(b"x=1\n")
        second.write_bytes(b"y=2\n")
        self.git("add", "a.py", "b.py")
        second.write_bytes(b"y=2\nlocal=3\n")
        self.git("commit", "-qm", "partial", success=False)
        self.assertEqual(self.git("show", ":a.py"), b"x=1\n")
        self.assertEqual(self.git("show", ":b.py"), b"y=2\n")
        self.assertEqual(first.read_bytes(), b"x=1\n")
        self.assertEqual(second.read_bytes(), b"y=2\nlocal=3\n")

    def test_deleted_files_stay_deleted_and_non_python_files_stay_unchanged(self) -> None:
        source = self.root / "delete.py"
        source.write_bytes(b"old = 1\n")
        self.git("add", "delete.py")
        self.git("commit", "-qm", "base")
        source.unlink()
        (self.root / "new.py").write_bytes(b"value=3")
        markdown = b"```python\nx=1\n```\n"
        (self.root / "note.md").write_bytes(markdown)
        self.git("add", "--", "delete.py", "new.py", "note.md")
        self.git("commit", "-qm", "replace")
        self.assertFalse(self.git("ls-files", "--", "delete.py"))
        self.assertEqual(self.git("show", "HEAD:new.py"), b"value = 3\n")
        self.assertEqual(self.git("show", "HEAD:note.md"), markdown)

    def test_unstaged_syntax_error_does_not_block_a_clean_index(self) -> None:
        source = self.root / "a.py"
        source.write_bytes(b"x = 1\n")
        self.git("add", "a.py")
        source.write_bytes(b"x = (\n")
        self.git("commit", "-qm", "clean index")
        self.assertEqual(self.git("show", "HEAD:a.py"), b"x = 1\n")
        self.assertEqual(source.read_bytes(), b"x = (\n")
        self.git("add", "a.py")
        self.git("commit", "-qm", "invalid syntax", success=False)
        self.assertEqual(self.git("show", ":a.py"), b"x = (\n")
