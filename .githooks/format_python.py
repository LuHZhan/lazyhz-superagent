"""按暂存的 pyproject.toml 格式化所有已跟踪的 Python 文件，保留未暂存的编辑。"""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def _git(*args: str, data: bytes | None = None) -> bytes:
    """在 Git 传给钩子的索引上操作，文件名和补丁不经过终端编码转换。"""
    return subprocess.run(["git", *args], input=data, stdout=subprocess.PIPE, check=True).stdout


def _format_patch(ruff: str, snapshot: Path) -> bytes:
    """在临时目录中格式化暂存快照，只生成普通 Python 文件的内容差异。"""
    entries = _git("ls-files", "--stage", "-z", "--", "*.py", "pyproject.toml")
    paths = []
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        info, name = entry.split(b"\t", 1)
        # 排除符号链接和子模块，防止格式化器沿链接写到快照之外。
        if info.split()[0] in (b"100644", b"100755"):
            paths.append(name)
    if b"pyproject.toml" not in paths:
        sys.exit("pre-commit: 暂存区缺少根目录 pyproject.toml。")
    _git("checkout-index", "--stdin", "-z", f"--prefix={snapshot.as_posix()}/", data=b"\0".join(paths) + b"\0")
    # 显式传入已跟踪文件，覆盖默认排除目录中的源码。分批避免超过 Windows 命令行长度限制。
    files = [os.fsdecode(name) for name in paths if name.endswith(b".py")]
    for offset in range(0, len(files), 100):
        subprocess.run(
            [
                ruff,
                "format",
                "--config",
                "pyproject.toml",
                "--no-cache",
                "--quiet",
                "--",
                *files[offset : offset + 100],
            ],
            cwd=snapshot,
            check=True,
        )
    return _git(
        "--no-optional-locks",
        f"--work-tree={snapshot}",
        "diff",
        "--no-color",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--diff-filter=M",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "--binary",
        "--",
        "*.py",
    )


def main() -> None:
    """只在补丁涉及的文件与暂存版本一致时，同时更新工作区和暂存区。"""
    # Git 可能传入相对路径（含部分提交的临时索引）。切换 --work-tree 后仍要读取同一份索引。
    if index := os.environ.get("GIT_INDEX_FILE"):
        os.environ["GIT_INDEX_FILE"] = os.path.abspath(index)
    local = Path(sys.executable).with_name("ruff.exe" if sys.platform == "win32" else "ruff")
    ruff = str(local) if local.is_file() else shutil.which("ruff")
    if not ruff:
        sys.exit("pre-commit: 未找到 Ruff，请在项目虚拟环境中安装 dev 依赖。")
    with TemporaryDirectory(prefix="sa-ruff-") as directory:
        patch = _format_patch(ruff, Path(directory))
    if patch:
        # Git 一次校验整份补丁。若文件还含未暂存改动，不自动覆盖或暂存这些改动。
        try:
            _git("apply", "--index", "--whitespace=nowarn", "-", data=patch)
        except subprocess.CalledProcessError:
            sys.exit("pre-commit: 无法安全应用格式化。请检查上述文件的未暂存改动，保留所需改动后重试。")
        print("pre-commit: 已将 Ruff 格式化结果同步到工作区和暂存区。")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
