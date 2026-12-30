"""在测试边界将固定的项目知识、用户验收规格和当前设备授权求交。"""

from copy import deepcopy
from dataclasses import dataclass

from ..ontology.semantics import SemanticSnapshot
from ..vac.program import READS, ensure_acceptance, validate_spec
from ..vac.VaCBindings import DeviceBindings, Target
from ..vac.VaCIR import AcceptanceSpec, VaCIR
from .protocol import Criterion, PlanStep, check
from .vac_targets import bind_targets

READ_PERMISSIONS = {
    "find": "find_element",
    "bounds": "find_element",
    "require": "find_element",
    "visible": "read_visibility",
    "wait_until": "wait_until_visible",
    "read_position": "read_position",
}
CAPABILITIES = {
    "find": "确认唯一控件，记录边界。缺失或不唯一时待定。",
    "bounds": "采集当前控件矩形。内联表达式使用同一帧重新计算。",
    "visible": "读取可见性。目标不明时返回未知，不构成断言。",
    "wait_until": "只读轮询直到目标可见，超时待定。",
    "require": "要求本帧目标可见，否则停止并报告待定。",
    "read_position": "记录位置基线。position_unchanged 必须在准备完成后、触发前读取一次。",
    "tap": "点击已确认目标中心，或用 point.safe_point.subtract 指定两个 bounds 的差集。",
    "swipe": "在目标范围内按 direction 滑动一次。方向为 up、down、left、right。",
    "back": "在验收目标可见且前台与键盘状态允许时返回一次。",
}


def _preset_actions(spec: AcceptanceSpec, targets: dict[str, Target], preset: DeviceBindings) -> set[str]:
    """把项目 Skill 的原有动作上限映射为基础操作，不能把坐标权限升级成任意控件权限。"""
    configured = preset["targets"]
    check(preset["screen"] == spec["screen"], "项目 Skill 限定了其他页面")
    for name, selector in targets.items():
        check(name in configured and selector.items() <= configured[name].items(), f"{name} 与项目 Skill 的定位不符")
    actions = set(preset["actions"])
    allowed = {key for key, permission in READ_PERMISSIONS.items() if permission in actions}
    if spec["prepare"]:
        check("tap_element" in actions, "项目 Skill 未授权准备点击")
    trigger = spec["trigger"]
    if trigger:
        action, target = trigger["action"], trigger["target"]
        subject = configured[spec["target"]]
        if action == "tap" and "exclude" in trigger:
            check("tap_outside" in actions and subject.get("outside") == target, "项目 Skill 未授权此区域点击")
        elif action == "swipe":
            check(
                "swipe_down" in actions and trigger["direction"] == "down" and subject.get("handle") == target,
                "项目 Skill 未授权此方向或手柄",
            )
        elif action == "back":
            check("press_back" in actions, "项目 Skill 未授权返回键")
        else:
            check("tap_element" in actions, "项目 Skill 未授权点击")
        check(allowed & {"require", "wait_until"}, "项目 Skill 缺少确认触发前提的权限")
    if spec["property"] == "position_unchanged":
        check("read_position" in allowed, "项目 Skill 未授权读取位置")
    return allowed


def _bind_spec(snapshot: SemanticSnapshot, spec: AcceptanceSpec, step: PlanStep) -> DeviceBindings:
    """只绑定本项引用的真实控件，在冻结的包名和项目预设内收窄权限。"""
    names = {spec["screen"], spec["target"], *spec["prepare"]}
    trigger = spec["trigger"]
    if trigger:
        names.add(trigger["target"])
    targets = {}
    for name in sorted(names):
        mapping = snapshot.project["mappings"].get(name)
        check(mapping and "symbol" not in mapping, f"{name} 缺少可用的设备映射")
        targets[name] = {k: v for k, v in mapping.items() if k != "sources"}
    config = bind_targets(step["package"], spec["screen"], targets)
    allowed = set(READS)
    if preset := step.get("vac"):
        check(step["package"] == preset["package"], "项目 Skill 限定了其他应用")
        allowed = _preset_actions(spec, targets, preset)
        for name in list(targets):
            if container := preset["targets"][name].get("container"):
                mapping = snapshot.project["mappings"].get(container, {})
                selector = {k: v for k, v in mapping.items() if k in ("id", "description")}
                check(selector and selector.items() <= preset["targets"][container].items(), "项目 Skill 容器映射不符")
                targets.setdefault(container, selector)
                targets[name]["container"] = container
        bind_targets(step["package"], spec["screen"], targets)
    if spec["prepare"]:
        allowed.add("tap")
    if trigger:
        allowed.add(trigger["action"])
    check(allowed, "缺少可执行的基础操作")
    return {**config, "actions": sorted(allowed), "spec": spec}


@dataclass(frozen=True)
class VaCOntologySnapshot:
    """设备绑定属于本次尝试，不写入项目知识。"""

    knowledge: SemanticSnapshot
    bindings: dict[str, DeviceBindings]
    gaps: dict[str, str]

    def manifest(self) -> dict[str, object]:
        """按验收项列出允许引用的名称和操作，不注入整份本体。"""
        coverage = {
            key: {"actions": conf["actions"], "targets": sorted(conf["targets"])} for key, conf in self.bindings.items()
        }
        return {**self.knowledge.manifest(), "coverage": coverage, "gaps": self.gaps}

    def capability(self, name: str) -> str:
        """仅提供基础操作，不向新程序开放旧的场景宏。"""
        allowed = {key for value in self.bindings.values() for key in value["actions"]}
        if name == "index":
            return "\n".join(f"{key} · {CAPABILITIES[key]}" for key in sorted(allowed))
        check(isinstance(name, str) and name in allowed, "未授权的程序能力")
        return CAPABILITIES[name]

    def bindings_for(self, criterion: str) -> DeviceBindings:
        """缺少规格或项目依据时禁止自行指定控件。"""
        check(criterion in self.bindings, f"{criterion} 缺少已核对的本体依据")
        return deepcopy(self.bindings[criterion])

    def validate_plan(self, criterion: str, plan: VaCIR) -> dict[str, object]:
        """预检后记录精确的项目、领域版本和独立验收规格。"""
        spec = self.bindings[criterion]["spec"]
        ensure_acceptance(plan, spec)
        return {**self.knowledge.manifest(), **spec}


def bind_snapshot(
    knowledge: SemanticSnapshot,
    criteria: list[Criterion],
    step: PlanStep,
    changed: list[str],
) -> VaCOntologySnapshot:
    """按节点隔离验收项，过期来源只报告缺口，不将过期内容交给模型。"""
    bindings, gaps = {}, {}
    for item in criteria:
        key, spec = item["id"], item.get("vac")
        if not spec or spec["step_id"] != step["id"]:
            gaps[key] = "本节点没有已确认的 VaC 规格"
        elif changed:
            gaps[key] = f"项目知识来源已变化，请重新维护（{changed[0]}）"
        else:
            try:
                bindings[key] = _bind_spec(knowledge, validate_spec(spec), step)
            except ValueError as error:
                gaps[key] = str(error)
    return VaCOntologySnapshot(knowledge, bindings, gaps)
