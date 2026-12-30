"""在动态 Android 界面采集只读快照。辅助程序仅由 SA 自带源码构建。"""

import os
import shutil
import subprocess
import time
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


@lru_cache(maxsize=1)
def _build_helper() -> bytes:
    """使用本机 Android SDK 构建测试类，不读取或执行被测仓库的构建脚本。"""
    sdk = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if not sdk and os.name == "nt":
        sdk = str(Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk")
    if not sdk:
        raise ValueError("动态界面采集需要本机 Android SDK")
    root = Path(sdk)
    platforms = sorted(
        p.parent
        for p in root.glob("platforms/android-*/uiautomator.jar")
        if (p.parent / "optional/android.test.base.jar").is_file()
    )
    compilers = sorted(root.glob("build-tools/*/lib/d8.jar"))
    studio = Path(os.environ.get("ProgramFiles", "")) / "Android/Android Studio/jbr/bin"
    if not platforms or not compilers:
        raise ValueError("动态界面采集需要 Android 平台 SDK 与 D8")
    platform = platforms[-1]
    android = str(platform / "android.jar")
    ui = str(platform / "uiautomator.jar")
    javac = str(studio / "javac.exe") if os.name == "nt" and (studio / "javac.exe").is_file() else shutil.which("javac")
    if not javac:
        raise ValueError("动态界面采集需要 JDK")
    java = str(Path(javac).with_name("java.exe" if os.name == "nt" else "java"))
    with TemporaryDirectory(prefix="sa-vac-") as tmp:
        jar = Path(tmp) / "snapshot.jar"
        source = Path(__file__).with_name("android") / "Hierarchy.java"
        cp = os.pathsep.join((android, ui, str(platform / "optional/android.test.base.jar")))
        subprocess.run(
            [javac, "-proc:none", "-source", "8", "-target", "8", "-cp", cp, "-d", tmp, str(source)],
            cwd=tmp,
            capture_output=True,
            timeout=20,
            check=True,
        )
        subprocess.run(
            [
                java,
                "-cp",
                str(compilers[-1]),
                "com.android.tools.r8.D8",
                "--min-api",
                "26",
                "--lib",
                android,
                "--classpath",
                ui,
                "--output",
                str(jar),
                str(Path(tmp) / "sa/vac/Hierarchy.class"),
            ],
            cwd=tmp,
            capture_output=True,
            timeout=20,
            check=True,
        )
        return jar.read_bytes()


def capture_hierarchy(adb: list[str], deadline: float) -> bytes:
    """使用唯一临时路径采集一次 XML。只清理本次部署的辅助类和窗口快照。

    Args:
        adb: 已绑定端口和唯一设备的 ADB 命令前缀。
        deadline: 本次只读操作的截止时间。

    Returns:
        当前活动窗口的界面树字节。
    """
    name = "sa-vac-" + uuid4().hex
    remote = "/data/local/tmp/" + name
    jar, xml = remote + ".jar", remote + ".xml"

    def invoke(*args: str) -> bytes:
        """每个命令都受同一剩余时限约束。"""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("动态界面采集已超时")
        return subprocess.run([*adb, *args], capture_output=True, check=True, timeout=remaining).stdout

    data = _build_helper()
    with TemporaryDirectory(prefix="sa-vac-") as folder:
        path = Path(folder) / "snapshot.jar"
        path.write_bytes(data)
        try:
            invoke("push", str(path), jar)
            status = invoke(
                "exec-out",
                "uiautomator",
                "runtest",
                jar,
                "-s",
                "-e",
                "snapshot",
                name + ".xml",
                "-c",
                "sa.vac.Hierarchy",
            )
            if b"OK (1 test)" not in status or b"FAILURES" in status:
                raise ValueError("动态界面采集失败，设备无法读取当前窗口")
            return invoke("exec-out", "cat", xml)
        finally:
            subprocess.run([*adb, "shell", "rm", "-f", jar, xml], timeout=5, check=True, capture_output=True)
