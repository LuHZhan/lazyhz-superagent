"""在验证流程中连接项目本体和 VaC。这里解释控件、设备观测和验收动作。"""

import re
from copy import deepcopy
from dataclasses import dataclass
from typing import TypedDict

from ..ontology import Ontology, SourceIndex, build_ontology
from ..ontology.versions import Definition
from ..vac.VaCBindings import (
    READ_ACTIONS,
    REQUIRED_TARGET_LINKS,
    DeviceBindings,
    Target,
)
from ..vac.VaCDriver import PreconditionNotMet
from ..vac.VaCIR import VaCIR
from ..vac.VaCPage import Page
from .protocol import PlanStep, check, nonempty
from .vac_targets import BUILTIN_ACTIONS, bind_targets

PROPERTIES = {"visible", "position_unchanged"}
LINKS = set(REQUIRED_TARGET_LINKS.values())
INTERACTIONS = set(BUILTIN_ACTIONS) - READ_ACTIONS


class CoverageLink(TypedDict):
    """验收项在本轮核验中对应的页面、目标和触发动作。"""

    screen: str
    target: str
    trigger: str


class _VersionedLink(CoverageLink):
    version: int


@dataclass(frozen=True)
class BoundPage:
    """将可复用的页面定义、只读本体与本次授权的设备绑定放在一起。"""

    definition: Definition
    model: Ontology
    bindings: DeviceBindings

    def observe(self, xml: str) -> dict[str, bool | None]:
        """仅在确认页面时标出能定位的控件，未展开与未定位都不能证明不存在。

        Args:
            xml: SA 在操作前读取的一份界面树。

        Returns:
            实例名称到本次定位结果的映射，供规划参考，不能用于判定。
        """
        snapshot = Page(xml, self.bindings)
        try:
            snapshot.require_screen()
        except PreconditionNotMet:
            return {}
        # 这是操作前的定位提示。折叠、缺失和歧义均不能提前当作验收结果。
        return {name: True if snapshot.visible(name) is True else None for name in self.model.instances}


@dataclass(frozen=True)
class VaCOntologySnapshot:
    """只属于本次尝试的页面版本、验收关联和证据缺口。"""

    pages: dict[str, BoundPage]
    versions: dict[str, int]
    observations: dict[str, dict[str, bool | None]]
    coverage: dict[str, CoverageLink]
    gaps: dict[str, str]

    def read(self, screen: str) -> dict[str, object]:
        """查询本次固定版本，不把其他任务的验收要求或界面树交给 Tester。

        Args:
            screen: 页面名，空串表示索引。

        Returns:
            当前页的来源、定义和定位结果，或本次范围及缺口。
        """
        check(isinstance(screen, str), "本体页面名无效")
        if not screen:
            return deepcopy({"versions": self.versions, "coverage": self.coverage, "gaps": self.gaps})
        check(screen in self.pages, "页面不属于本次建模范围")
        return deepcopy({
            "version": self.versions[screen],
            "page": self.pages[screen].definition,
            "observed": self.observations[screen],
        })

    def bindings_for(self, criterion: str) -> DeviceBindings:
        """按已关联的验收项取出控件配置。缺少证据的验收项不能调用驱动。

        Args:
            criterion: 用户确认的验收项编号。

        Returns:
            SA 已验证的单页绑定。
        """
        check(criterion in self.coverage, f"{criterion} 缺少已核对的本体依据")
        return self.pages[self.coverage[criterion]["screen"]].bindings

    def validate_plan(self, criterion: str, plan: VaCIR) -> _VersionedLink:
        """在任何操作前核对本项，并生成跟随验收请求存档的关联信息。

        Args:
            criterion: 当前验收项编号。
            plan: 已通过执行器预检的检查。

        Returns:
            本次使用的版本和验收关联。
        """
        link = self.coverage[criterion]
        screen = link["screen"]
        check_plan(plan, self.pages[screen], link)
        return {**link, "version": self.versions[screen]}


def _matches_literal(selector: str, excerpt: str, resource_id: bool) -> bool:
    """按字面量核对标识，能排除名称前缀误匹配，不能证明控件实际可见。

    Args:
        selector: 完整资源 ID 或无障碍描述。
        excerpt: SA 从该行取得的片段。
        resource_id: 是否允许 Android 的资源名简写。

    Returns:
        是否包含完整字符串字面量、XML 资源引用或 R.id 常量。
    """
    token = selector
    if resource_id and ":" in selector:
        package, _, token = selector.partition(":id/")
        if not package or not token or ":" in token or "/" in token:
            return False
    if any(quote + value + quote in excerpt for value in (token, selector) for quote in ('"', "'", "`")):
        return True
    return resource_id and re.search(r"(?:@\+?id/|\bR\.id\.)" + re.escape(token) + r"(?![\w.-])", excerpt) is not None


def ground_instances(page: dict[str, object], sources: SourceIndex) -> Definition:
    """核对 Android 控件的字面量，将临时来源编号换成可复核的文件位置。

    Args:
        page: 建模会话提交的候选页面。
        sources: 本次会话内由受信检索器取得的证据。

    Returns:
        不保存源码片段和临时编号的页面副本。

    Raises:
        ValueError: 控件缺少唯一标识，或引用的源码不能支持该标识。
    """
    result = deepcopy(page)
    instances = result.get("instances")
    check(isinstance(instances, dict) and 1 <= len(instances) <= 64, "本体需要 1–64 个实例")
    for name, item in instances.items():
        check(isinstance(item, dict) and {"class", "sources"} <= item.keys()
              and item.keys() <= {"class", "id", "description", "slots", "sources", "label"},
              f"{name} 实例字段无效")
        check(len(item.keys() & {"id", "description"}) == 1, f"{name} 需要一种控件标识")
        selector = item.get("id", item.get("description"))
        check(nonempty(selector) and len(selector) <= 512 and selector.isprintable(), f"{name} 控件标识无效")
        evidence = sources.resolve(name, item["sources"])
        check(any(_matches_literal(selector, text, "id" in item) for text in evidence.excerpts),
              f"{name} 的标识没有对应的源码常量")
        item["sources"] = evidence.locations
    return result


def _ensure_capabilities(model: Ontology, allowed: set[str]) -> None:
    """逐类核对驱动认识的属性、关系和动作，未实例化的类也不能声明越权行为。

    Args:
        model: 已完成继承与关系类型检查的项目本体。
        allowed: 平台内置动作与可选项目预设的交集。

    Raises:
        ValueError: 槽不受设备支持、动作未授权或动作缺少依赖。
    """
    for name, kind in model.classes.items():
        check(kind.actions <= allowed, f"{name} 动作未授权")
        for slot, value_type in kind.slots.items():
            if slot in PROPERTIES:
                check(value_type == "bool", f"{slot} 必须是布尔属性")
            else:
                check(slot in LINKS and value_type != "bool", f"{name}.{slot} 需要驱动支持的关系类型")
        if "position_unchanged" in kind.slots:
            check("read_position" in allowed, "未授权位置比较")
        for action in kind.actions:
            link = REQUIRED_TARGET_LINKS.get(action)
            check(not link or link in kind.slots, f"{name} 的 {action} 缺少 {link} 槽")


def _build_targets(
    model: Ontology, definition: Definition, preset: DeviceBindings | None,
) -> dict[str, Target]:
    """把已核对的实例关系和选择器转换为驱动目标，逐项限制在项目预设内。

    Args:
        model: 可查询实例及其继承动作的本体。
        definition: 含来源与 Android 标识的实例原文。
        preset: 冻结的项目 Skill 绑定，未设置时只受平台限制。

    Returns:
        VaC 可识别的控件名称、定位方式及关联。

    Raises:
        ValueError: 定位冲突、动作缺少必要关联或绑定超出预设。
    """
    targets = {}
    selectors = set()
    for name, instance in model.instances.items():
        item = definition["instances"][name]
        field = "id" if "id" in item else "description"
        selector = (field, item[field])
        check(selector not in selectors, f"{name} 与另一个实例共用同一标识")
        selectors.add(selector)

        if "position_unchanged" in instance.kind.slots:
            check("read_position" in instance.kind.actions, f"{name} 比较位置前必须能读取位置")
        for action in instance.kind.actions:
            link = REQUIRED_TARGET_LINKS.get(action)
            check(not link or link in instance.relations, f"{name} 缺少动作 {action} 所需的 {link} 关联")
        targets[name] = {field: item[field], **instance.relations}
        if preset:
            configured = preset["targets"].get(name, {})
            check(targets[name].items() <= configured.items(), f"{name} 未登记或与项目 Skill 的绑定不符")
    return targets


def compile_page(page: Definition, step: PlanStep) -> BoundPage:
    """将带有来源的页面拆成本体语义和设备定位，再按本次权限绑定。

    Args:
        page: 已核对来源的新页面或本次获准复用的页面版本。
        step: 冻结的应用和可选项目 Skill。

    Returns:
        交给规则生成与预检阶段使用的绑定页面。

    Raises:
        ValueError: 定义无效、动作不获授权或绑定超出应用范围。
    """
    check(page.keys() == {"screen", "classes", "instances"}, "本体页面字段无效")
    screen = page["screen"]
    preset = step.get("vac")
    allowed = set(BUILTIN_ACTIONS)
    if preset:
        allowed.intersection_update(preset["actions"])
        check(screen == preset["screen"], "本体不能更换项目 Skill 的页面")
        check(step["package"] == preset["package"], "本体不能更换项目 Skill 的应用")

    classes = page["classes"]
    check(isinstance(classes, dict) and 1 <= len(classes) <= 64, "本体需要 1–64 个类")
    # Android 标识和证据只用于绑定、存档，不属于类或实例的业务定义。
    instances = {
        name: {key: value for key, value in item.items() if key not in {"id", "description", "sources"}}
        for name, item in page["instances"].items()
    }
    model = build_ontology(classes, instances)
    _ensure_capabilities(model, allowed)
    targets = _build_targets(model, page, preset)
    actions = {action for item in model.instances.values() for action in item.kind.actions}
    check(actions, "本体页面至少需要一个可用的读取或操作动作")
    bindings = bind_targets(step["package"], screen, targets, actions=actions)

    # 模型列举动作的顺序没有业务含义，同一组动作不能触发新版本。
    definition = deepcopy(page)
    for spec in definition["classes"].values():
        if "actions" in spec:
            spec["actions"].sort()
    return BoundPage(definition, model, bindings)


def check_coverage(
    coverage: dict[str, CoverageLink], gaps: dict[str, str], criteria: dict[str, str], pages: dict[str, BoundPage],
) -> None:
    """核对当前需求的覆盖范围，不把本次任务的预期写进可复用的页面。

    Args:
        coverage: 每个可检查项的页面、核对对象和指定动作。
        gaps: 缺少可靠目标或能力的验收项及原因。
        criteria: 用户已确认的验收清单。
        pages: 本次通过校验的候选页面。
    """
    check(isinstance(coverage, dict) and isinstance(gaps, dict)
          and set(coverage).isdisjoint(gaps) and (coverage.keys() | gaps.keys()) == criteria.keys(),
          "建模必须逐项列出已关联的验收项或缺口")
    check(all(nonempty(reason) and len(reason) <= 500 for reason in gaps.values()), "需要简明的证据缺口说明")
    used = set()
    for key, link in coverage.items():
        check(isinstance(link, dict) and link.keys() == {"screen", "target", "trigger"}
              and all(isinstance(v, str) for v in link.values()), f"{key} 的验收关联字段无效")
        screen, target, trigger = link["screen"], link["target"], link["trigger"]
        check(screen in pages and target in pages[screen].model.instances, f"{key} 缺少本体页面或实例")
        target_type = pages[screen].model.instances[target].kind
        check(target_type.slots.keys() & PROPERTIES, f"{key} 核对对象缺少可观察属性")
        check(not trigger or trigger in INTERACTIONS & target_type.actions, f"{key} 指定动作不适用于核对目标")
        used.add(screen)
    check(used == pages.keys(), "不能发布与本次验收无关的页面")


def check_plan(plan: VaCIR, page: BoundPage, link: CoverageLink) -> None:
    """核对已通过 VaC 预检的动作类型、核对对象与最终观测之间的关系。

    Args:
        plan: 本次独立检查的有序动作和最终断言。
        page: 当前已冻结的本体页面。
        link: 此验收项在建模阶段确定的目标和指定触发动作。
    """
    interactions = []
    for step in plan["steps"]:
        action, target = step["action"], step["target"]
        check(action in page.model.instances[target].kind.actions, f"{target} 未声明动作 {action}")
        if action in INTERACTIONS:
            interactions.append(step)
    for rule in plan["expect"]:
        check(rule["property"] in page.model.instances[rule["target"]].kind.slots, "断言属性不属于该目标的类")
    check(any(rule["target"] == link["target"] for rule in plan["expect"]), "缺少验收目标的断言")
    if not link["trigger"]:
        # 允许点击其他入口准备页面。返回键会改变整个页面，不能借其他控件名绕过。
        for step in interactions:
            check(step["target"] != link["target"] and step["action"] != "press_back",
                  "仅核对状态时不能直接操作核对目标或使用返回键，请明确指定触发动作")
        return

    required = {"action": link["trigger"], "target": link["target"]}
    check(interactions and interactions[-1] == required and interactions.count(required) == 1,
          "指定触发动作必须执行一次，取证前不能再用其他操作改变结果")
