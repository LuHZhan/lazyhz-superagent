"""两层 Builder 共用的元模型。存储格式仍为 v1，构建模板单独校验新候选。"""

import re
from collections.abc import Callable

METAMODEL = 1
NAME = re.compile(r"[\w.-]{1,100}")
PROJECT_KINDS = ("entity", "capability", "state", "event", "component", "service")
TEMPLATE = {
    "version": METAMODEL,
    "terms": "术语表，标识映射到 {definition, sources}。项目术语按 project_kinds 要求给出 kind。",
    "relations": "有向关系数组，每项 {from, type, to, sources}。起点必须在本层。",
    "constraints": "约束数组，每项 {term, rule, sources}。term 必须在本层。",
    "mappings": "仅项目可用。可选实现映射，与术语分开。不能保存运行时观察。",
    "evidence": "sources 为 1–8 个本轮已提供的来源编号。位置与版本由 SA 生成。",
    "limits": {"terms": 128, "relations": 256, "constraints": 256, "text": 500},
}


def valid_text(value: object, limit: int = 500) -> bool:
    """限制进入知识库的名称和描述为非空单行文本。"""
    return isinstance(value, str) and 0 < len(value) <= limit and value == value.strip() and value.isprintable()


def ground_graph(
    proposal: dict,
    external: set[str],
    bind: Callable[[dict, str], dict],
    *,
    typed: bool,
) -> dict:
    """核对候选中的术语、关系、约束和来源，层间引用只允许从下层指向上层。

    Args:
        proposal: Builder 返回的候选，标识使用本层局部名。
        external: 允许作为关系终点的上层完整标识。
        bind: 本层专用的证据核对函数。
        typed: 是否要求项目业务和实现术语声明种类。

    Returns:
        已绑定来源、按稳定顺序排列的语义图。

    Raises:
        ValueError: 结构、引用或证据不符合构建模板。
    """
    limits = TEMPLATE["limits"]
    terms = proposal.get("terms")
    if (
        not isinstance(terms, dict)
        or not 1 <= len(terms) <= limits["terms"]
        or not all(isinstance(k, str) and NAME.fullmatch(k) for k in terms)
    ):
        raise ValueError("需要 1–128 个具有有效标识的术语")
    fields = {"definition", "sources", "kind"} if typed else {"definition", "sources"}
    result = {"terms": {}}
    for name, term in terms.items():
        if (
            not isinstance(term, dict)
            or term.keys() != fields
            or not valid_text(term["definition"], limits["text"])
            or (typed and term["kind"] not in PROJECT_KINDS)
        ):
            raise ValueError(f"{name} 的术语字段、定义或种类无效")
        result["terms"][name] = bind(term, name)
    for group, keys in (("relations", {"from", "to", "type", "sources"}), ("constraints", {"term", "rule", "sources"})):
        items = proposal.get(group)
        if not isinstance(items, list) or len(items) > limits[group]:
            raise ValueError(f"{group} 必须是最多 256 项的数组")
        result[group] = []
        for item in items:
            if (
                not isinstance(item, dict)
                or item.keys() != keys
                or not all(valid_text(item[f], limits["text"]) for f in keys - {"sources"})
            ):
                raise ValueError(f"{group} 字段无效")
            key = item.get("term", item.get("from"))
            if key not in terms or ("to" in item and item["to"] not in terms and item["to"] not in external):
                raise ValueError(f"{group} 引用了未登记术语或未选择的领域")
            result[group].append(bind(item, key))
        result[group].sort(key=lambda row: tuple(row[k] for k in sorted(keys)))
    return result


def ensure_business_link(graph: dict) -> None:
    """要求业务对象或能力经项目内关系连接到 React 的实现概念。

    Args:
        graph: 已核对端点的项目图，关系方向保留在原图中。

    Raises:
        ValueError: 缺少有技术依据的业务关系，或将业务对象直接当作组件。
    """
    terms = graph["terms"]
    adjacent = {key: set() for key in terms}
    linked = set()
    for edge in graph["relations"]:
        key, target = edge["from"], edge["to"]
        if target in terms:
            adjacent[key].add(target)
            adjacent[target].add(key)
        elif target.startswith("react:"):
            if terms[key]["kind"] in ("entity", "capability"):
                raise ValueError(f"{key} 不能直接指向 {target}，业务术语应通过项目实现或状态关联 React")
            linked.add(key)
    pending = list(linked)
    while pending:
        key = pending.pop()
        if terms[key]["kind"] in ("entity", "capability"):
            return
        for other in adjacent[key] - linked:
            pending.append(other)
            linked.add(other)
    raise ValueError("项目缺少从业务对象或能力到 React 实现的关系链")
