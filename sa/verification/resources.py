"""管理本机 Docker 测试环境、设备和服务。安装目录只从系统登记和本机配置中选择。"""

import hashlib
import os
import re
import tomllib
from collections.abc import Set as AbstractSet
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypedDict

import tomlkit
from tomlkit.exceptions import TOMLKitError

from ..execution.environments import Environment, EnvironmentCatalog
from .protocol import check


def _windows_roots() -> list[Path]:
    """读取 Windows 安装信息，不启动 MuMu 或扫描磁盘。

    Returns:
        MuMu 安装程序登记的目录。
    """
    if os.name != "nt":
        return []
    import winreg

    roots = []
    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, key, 0, winreg.KEY_READ | view) as handle:
                    location, _ = winreg.QueryValueEx(handle, "InstallLocation")
            except OSError:
                continue
            if isinstance(location, str):
                roots.append(Path(location))
    return roots


class _ResourceInventory(TypedDict):
    """工作台可见的配置和设备状态，不含本机安装路径。"""

    resourceRevision: str
    resourceToml: str
    resources: dict[str, dict[str, dict[str, object]]]
    busyDevices: list[str]
    installations: dict[str, str]


def _installations(devices: dict[str, dict[str, object]]) -> dict[str, tuple[Path, str]]:
    """合并系统和已登记设备，按本地有效目录去重。

    Args:
        devices: 配置文件中的设备表。

    Returns:
        选项 ID 对应的本地目录和展示标签。
    """
    candidates = [(root, "Windows 安装记录") for root in _windows_roots()]
    candidates.extend(
        (Path(row["root"]), f"已登记 · {key}")
        for key, row in devices.items()
        if row.get("type") == "android_mumu" and isinstance(row.get("root"), str)
    )
    options = {}
    for root, source in candidates:
        if not root.is_absolute() or (os.name == "nt" and len(root.drive) != 2):
            continue
        if not (root / "nx_main" / "MuMuManager.exe").is_file():
            continue
        identity = hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()
        drive = f" · {root.drive[0]} 盘" if root.drive else ""
        label = f"{root.name}{drive} · {source}"
        options.setdefault(identity, (root, label))
    return options


def inventory(path: Path, *, busy: AbstractSet[tuple[str, int]] = frozenset()) -> _ResourceInventory:
    """读取允许浏览的资源字段，安装目录不回传给客户端。

    Args:
        path: 本机执行环境配置。
        busy: 验证执行器此时持有的实例锁对应的路径和编号。

    Returns:
        资源、占用中的设备 ID、可用安装选项和并发编辑版本。
    """
    raw = path.read_bytes() if path.exists() else b""
    data = tomllib.loads(raw.decode("utf-8-sig"))
    allowed = {
        "environments": ("image", "cpus", "memory_mb", "network", "python", "enabled"),
        "services": ("environment", "driver", "container_port", "publish_host", "allow_outbound", "enabled"),
        "devices": ("type", "vm_index", "adb_server_port", "enabled"),
    }
    tables = {}
    for table, fields in allowed.items():
        rows = data.get(table, {})
        check(isinstance(rows, dict) and all(isinstance(v, dict) for v in rows.values()), f"{table} 配置无效")
        tables[table] = {k: {f: v[f] for f in fields if f in v} for k, v in rows.items()}
    for profile in tables["environments"].values():
        profile.setdefault("cpus", Environment.cpus)
        profile.setdefault("memory_mb", Environment.memory_mb)
        profile.setdefault("network", Environment.network)
    # 只预览白名单中的生效字段，设备安装路径和前端选择用的 ID 均不写入预览。
    preview = tomlkit.dumps({kind: rows for kind, rows in tables.items() if rows})
    devices = data.get("devices", {})
    options = _installations(devices)
    by_path = {root: key for key, (root, _) in options.items()}
    occupied = []
    for key, device in devices.items():
        root = device.get("root")
        tables["devices"][key]["installation"] = by_path.get(Path(root)) if isinstance(root, str) else None
        if isinstance(root, str) and type(device.get("vm_index")) is int:
            manager = Path(root) / "nx_main" / "MuMuManager.exe"
            if (str(manager).casefold(), device["vm_index"]) in busy:
                occupied.append(key)
    return {
        "resourceRevision": hashlib.sha256(raw).hexdigest(),
        "resourceToml": preview,
        "resources": tables,
        "busyDevices": occupied,
        "installations": {key: label for key, (_, label) in options.items()},
    }


def _values(
    kind: str,
    fields: dict[str, object],
    data: dict[str, dict[str, dict[str, object]]],
) -> dict[str, object]:
    """校验工作台表单并构造受控字段，不允许指定可执行路径或开放网络。

    Args:
        kind: 资源表名。
        fields: 提交的字段。
        data: 当前本机配置。

    Returns:
        经过校验的配置字段。

    Raises:
        ValueError: 字段、资源引用或数值范围无效。
    """
    check(isinstance(fields, dict) and type(fields.get("enabled")) is bool, "请选择资源启用状态")
    enabled = fields["enabled"]
    if kind == "environments":
        check(
            fields.keys() == {"image", "cpus", "memory_mb", "enabled"}, "Docker 环境只允许设置镜像、CPU、内存和启用状态"
        )
        check(
            isinstance(fields["image"], str)
            and type(fields["cpus"]) in (int, float)
            and type(fields["memory_mb"]) is int,
            "请填写镜像名、CPU 数量和整数内存配额",
        )
        return fields
    if kind == "devices":
        check(
            fields.keys() == {"installation", "vm_index", "adb_server_port", "enabled"},
            "只能选择本机已发现或已登记的 MuMu 安装，不能指定路径",
        )
        options = _installations(data.get("devices", {}))
        key = fields["installation"]
        check(isinstance(key, str) and key in options, "MuMu 安装已失效，请刷新后重新选择")
        index, port = fields["vm_index"], fields["adb_server_port"]
        check(type(index) is int and index >= 0, "实例编号必须是非负整数")
        check(type(port) is int and 1 <= port <= 65535, "ADB 服务端口必须在 1 到 65535 之间")
        return {
            "type": "android_mumu",
            "root": str(options[key][0]),
            "vm_index": index,
            "adb_server_port": port,
            "enabled": enabled,
        }
    check(fields.keys() == {"environment", "container_port", "enabled"}, "Metro 只接受环境、端口和启用状态")
    env, port = fields["environment"], fields["container_port"]
    check(isinstance(env, str) and env in data.get("environments", {}), "请选择已登记的 Docker 环境")
    check(not enabled or data["environments"][env].get("enabled", True) is True, f"Docker 环境 {env} 已停用")
    check(type(port) is int and 1 <= port <= 65535, "Metro 端口必须在 1 到 65535 之间")
    return {
        "driver": "expo_metro",
        "environment": env,
        "container_port": port,
        "publish_host": "127.0.0.1",
        "allow_outbound": False,
        "enabled": enabled,
    }


def _render_update(
    text: str,
    kind: str,
    key: str,
    values: dict[str, object],
    *,
    create: bool,
) -> str:
    """在原 TOML 文档中更新指定表，保留其他配置和注释。

    Args:
        text: 已核对版本的配置原文。
        kind: 资源表名。
        key: 资源标识。
        values: 校验过的修改字段。
        create: 是否新增资源。

    Returns:
        可供调用方重新解析并与预期配置比对的 TOML 文本。

    Raises:
        ValueError: TOML 文档无法安全编辑。
    """
    try:
        doc = tomlkit.parse(text)
        if "environments" not in doc:
            doc.add("environments", tomlkit.table())
        if kind not in doc:
            doc.add(kind, tomlkit.table())
        if create:
            doc[kind].add(key, tomlkit.table())
        doc[kind][key].update(values)
        return doc.as_string()
    except TOMLKitError as error:
        raise ValueError("无法编辑本机资源配置，请检查 TOML 格式") from error


def save(path: Path, request: dict[str, object], *, catalog: EnvironmentCatalog | None = None) -> None:
    """在方案管理锁内更新单项资源，保留注释和表单外配置。

    Args:
        path: 本机配置文件路径。
        request: 带版本的创建或编辑请求。
        catalog: 经仓库权限检查后允许更新的运行时环境目录。

    Raises:
        ValueError: 配置冲突、未知字段或不支持的资源。
    """
    expected_keys = {"kind", "id", "create", "revision", "fields"}
    if "copy_from" in request:
        check(request.get("kind") == "environments" and request.get("create") is True, "只能复制到新环境")
        expected_keys.add("copy_from")
    check(request.keys() == expected_keys, "资源请求字段无效")
    kind, key, create = request["kind"], request["id"], request["create"]
    check(kind in ("environments", "devices", "services") and type(create) is bool, "请选择测试环境、设备或服务")
    check(isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,79}", key), "资源 ID 无效")
    check(path.resolve() == path.absolute(), "资源配置路径无效")
    raw = path.read_bytes() if path.exists() else b""
    check(request["revision"] == hashlib.sha256(raw).hexdigest(), "资源配置已有更新，请刷新后重试")
    text = raw.decode("utf-8-sig")
    data = tomllib.loads(text)
    table = data.get(kind, {})
    check(
        isinstance(table, dict) and (key not in table if create else key in table),
        "资源 ID 已存在" if create else "资源已不存在，请刷新",
    )
    existing = table.get(key, {})
    if kind == "environments":
        check(catalog is not None, "当前未配置 Docker 执行器")
    else:
        field, expected = ("type", "android_mumu") if kind == "devices" else ("driver", "expo_metro")
        check(create or isinstance(existing, dict) and existing.get(field) == expected, "此资源类型不能在工作台修改")
    fields = request["fields"]
    if not create and isinstance(fields, dict) and fields.keys() == {"enabled"} and fields["enabled"] is False:
        values = {"enabled": False}
    else:
        values = _values(kind, fields, data)
    if "copy_from" in request:
        source = request["copy_from"]
        check(isinstance(source, str) and source in table, "复制来源不存在，请刷新")
        # 进程数、非 root 用户、超时等沿用本机配置，不能通过网页自行指定。
        values = {**table[source], **values}
    output = _render_update(text, kind, key, values, create=create)
    data.setdefault(kind, {}).setdefault(key, {}).update(values)
    if "environments" not in data:
        data["environments"] = {}
    check(tomllib.loads(output) == data, "资源配置未能完整保留，已取消保存")
    path.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=path.parent) as folder:
        staged = Path(folder) / path.name
        staged.write_bytes(output.encode("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf8"))
        if kind == "environments":
            validated = EnvironmentCatalog.load(staged)
        check((path.read_bytes() if path.exists() else b"") == raw, "资源配置已有更新，请刷新后重试")
        staged.replace(path)
        if kind == "environments":
            catalog.update_one(key, validated)
