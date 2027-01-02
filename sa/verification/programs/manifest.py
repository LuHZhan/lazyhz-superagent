"""把试跑过的程序、验收条件和执行边界绑定成同一份待审内容。"""

from collections.abc import Mapping
from typing import TypedDict, cast

from ..protocol import PlanStep, check, nonempty, program_digest


class Program(TypedDict):
    """复跑所需的完整输入，不保存历史判定。"""

    source: str
    start: str
    design: str
    probe_id: str
    criteria: dict[str, str]
    commit: str
    environment: str
    image_id: str
    sdk_id: str
    device_actions: list[str]
    config_digest: str


def manifest(
    submission: Mapping[str, object], source: str, config: PlanStep, criteria: dict[str, str], commit: str
) -> Program:
    """只允许 Tester 引用真实试跑，环境、审批内容与权限由宿主填充。"""
    check(
        set(submission) == {"probe_id", "start", "design"}
        and all(nonempty(v) and len(str(v)) <= 4000 for v in submission.values()),
        "程序须指定试跑、起点和方法",
    )
    return Program(
        source=source,
        start=str(submission["start"]),
        design=str(submission["design"]),
        probe_id=str(submission["probe_id"]),
        criteria=criteria,
        commit=commit,
        environment=config["environment"],
        image_id=config["image_id"],
        sdk_id=config["sdk_id"],
        device_actions=config["device_actions"],
        config_digest=program_digest(config),
    )


def verify(
    program: Mapping[str, object], config: PlanStep, criteria: dict[str, str], commit: str, digest: str
) -> Program:
    """执行与复跑共用同一检查，防止借用其他节点的程序或扩权。"""
    check(
        config.get("sandbox") is True and program_digest(program) == digest and nonempty(program.get("source")),
        "审查程序摘要不匹配",
    )
    expected = manifest(
        {k: program.get(k) for k in ("probe_id", "start", "design")}, str(program["source"]), config, criteria, commit
    )
    check(program == expected, "程序、仓库版本、验收条件或权限与审批不一致")
    return cast(Program, program)
