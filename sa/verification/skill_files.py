"""工作台以结构化字段管理 SA 的测试 Skill，和运行时共用文件解析与设备授权。"""

import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypedDict

import yaml

from ..vac.VaCBindings import LINKS, READS, DeviceBindings, check_bindings
from .protocol import KEY, OBSERVATIONS, check, nonempty, parse_skill

# 仅发布工作台实际展示的字段，不回传本地文件的其他元数据。
VISIBLE = ("name", "roles", "tools", "body", "enabled", "vac", "revision")
OPTIONAL_TOOLS = {"device_status", "device_screenshot", "device_logs"}


class _DeviceAccess(TypedDict):
    requires_device: bool
    device_type: str
    tools: list[str]
    vac: DeviceBindings


class SkillPreview(TypedDict):
    markdown: str
    skill: dict[str, object]


def _real_test(fields: dict[str, object]) -> _DeviceAccess:
    """根据用户选择的行为确定驱动权限，禁止客户端直接指定手势工具。

    Args:
        fields: 表单中的 VaC 配置和附加观察工具。

    Returns:
        已核对的设备元数据。

    Raises:
        ValueError: 包名、控件、动作或设备授权不合法。
    """
    vac, optional = fields["vac"], fields["observations"]
    check(
        isinstance(optional, list) and all(isinstance(t, str) and t in OPTIONAL_TOOLS for t in optional),
        "仅可额外授权设备状态、截图和日志",
    )
    check(
        isinstance(vac, dict)
        and isinstance(vac.get("package"), str)
        and re.fullmatch(r"[a-zA-Z]\w*(?:\.[a-zA-Z]\w*)+", vac["package"], re.ASCII),
        "请填写有效的 Android 包名",
    )
    actions = vac.get("actions")
    check(isinstance(actions, list) and all(isinstance(a, str) for a in actions), "请勾选允许执行的动作")
    tools = ["device_ui_tree", *sorted(set(optional))]
    if set(actions) - READS:
        tools.append("device_action")
    check_bindings(vac, tools)
    for action in actions:
        if action in LINKS:
            check(
                any(LINKS[action] in target for target in vac["targets"].values()),
                f"{action} 需要配置控件关联 {LINKS[action]}",
            )
    return {"requires_device": True, "device_type": "android_mumu", "tools": tools, "vac": vac}


def _markdown(meta: dict[str, object], body: str) -> str:
    """生成与 SKILL.md 约定一致的 YAML 文件头和 Markdown 正文。

    Args:
        meta: 受控的角色和授权字段。
        body: 测试说明。

    Returns:
        可预览或写入的文本。
    """
    header = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False)
    return f"---\n{header}---\n{body.rstrip()}\n"


def configure(root: Path, request: dict[str, object], *, save: bool = False) -> SkillPreview:
    """预览或保存一个 Skill。预览无写入，实际保存由方案管理锁串行保护。

    Args:
        root: SA 测试 Skill 根目录。
        request: 资源 ID、版本和表单。
        save: 校验后是否写入磁盘。

    Returns:
        可公开的授权、步骤和预览文本。

    Raises:
        ValueError: ID 不合法、文件冲突或表单未通过运行时校验。
    """
    check(
        request.keys() == {"kind", "id", "create", "revision", "fields"} and request["kind"] == "skills",
        "Skill 请求字段无效",
    )
    key, create, fields = request["id"], request["create"], request["fields"]
    check(
        isinstance(key, str) and KEY.fullmatch(key) and not re.fullmatch(r"(?i)con|prn|aux|nul|com[1-9]|lpt[1-9]", key),
        "Skill ID 仅支持 1–80 位字母、数字、_ 和 -，不能使用系统保留名",
    )
    path = root / key / "SKILL.md"
    check(path.resolve() == path.absolute() and not path.is_symlink(), "Skill 路径不能指向其他位置")
    check(
        type(create) is bool and (not path.exists() if create else path.is_file()),
        "Skill ID 已存在" if create else "Skill 不存在，请刷新",
    )
    original = None if create else path.read_bytes()
    previous = {} if create else parse_skill(key, original)
    check(request["revision"] == previous.get("revision", ""), "Skill 已有更新，请刷新后重试")
    check(isinstance(fields, dict) and type(fields.get("enabled")) is bool, "请选择启用状态")
    roles = fields.get("roles")
    check(
        roles in (["real_test"], ["custom"]) if create else roles == previous["roles"],
        "请选择真实测试或自定义 Agent，已登记的角色不能变更",
    )
    required = {"name", "roles", "body", "enabled"}
    if "real_test" in roles:
        required.update(("observations", "vac"))
    elif "observations" in fields:
        required.add("observations")
    check(
        fields.keys() == required and nonempty(fields["name"]) and nonempty(fields["body"]),
        "请填写 Skill 名称与测试说明，不得指定额外授权字段",
    )
    meta = {"id": key, "name": fields["name"].strip(), "roles": roles, "enabled": fields["enabled"]}
    if "real_test" in roles:
        meta.update(_real_test(fields))
    elif "observations" in fields:
        tools = fields["observations"]
        allowed = OBSERVATIONS | {"device_status"}
        check(
            isinstance(tools, list) and all(isinstance(t, str) and t in allowed for t in tools),
            "自定义 Agent 仅可声明设备状态、截图、界面树和日志",
        )
        if tools:
            meta.update(requires_device=True, device_type="android_mumu", tools=sorted(set(tools)))
    elif previous.get("requires_device"):
        # 旧客户端未提交观察权限时保留原授权。
        meta.update({k: previous[k] for k in ("requires_device", "device_type", "tools")})
    markdown = _markdown(meta, fields["body"])
    draft = parse_skill(key, markdown.encode())
    if save:
        extra = {k: v for k, v in previous.items() if k not in (*VISIBLE, "id", "device_type", "requires_device")}
        output = _markdown({**extra, **meta}, fields["body"]).encode() if extra else markdown.encode()
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent) as folder:
            staged = Path(folder) / path.name
            staged.write_bytes(output)
            check((path.read_bytes() if path.exists() else None) == original, "Skill 已有更新，请刷新后重试")
            staged.replace(path)
    return {"markdown": markdown, "skill": {field: draft[field] for field in VISIBLE if field in draft}}
