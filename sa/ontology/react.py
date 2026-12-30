"""React 公共资料和构建契约。知识由独立模型会话抽取，来源只能由平台指定。"""

import hashlib
import json
import re

from .metamodel import METAMODEL, TEMPLATE, ground_graph

# 参考资料保留原始出处和摘要。更新任一条资料后，下次维护会重新建模。
_REFERENCES = {
    "props": ("passing-props-to-a-component", "父组件通过 props 将数据或函数传给子组件。子组件只读接收的 props。"),
    "state": (
        "state-as-a-snapshot",
        "组件每次渲染读取当次状态快照。更新状态会请求新的渲染，当前处理函数仍读取原快照。",
    ),
    "events": ("responding-to-events", "响应交互的事件处理函数可以是父组件传入的回调。传递函数和立即调用函数有区别。"),
    "sharing": (
        "sharing-state-between-components",
        "需要协调多个组件的状态时，可把状态提升到共同父组件，通过属性和回调协调子组件。",
    ),
    "render": ("conditional-rendering", "根据属性或状态等条件可以选择不同的 JSX，或不渲染部分内容。"),
    "identity": (
        "preserving-and-resetting-state",
        "组件状态与 UI 树中的位置和组件身份相关。改变类型或 key 可以重置状态。",
    ),
}
REACT_SOURCES = {
    key: {"url": "https://react.dev/learn/" + page, "summary": summary} for key, (page, summary) in _REFERENCES.items()
}
_CORE = ("component", "props", "state", "callback", "conditional_rendering")
REACT_PROMPT = """你是技术领域本体 Builder。依据元模型与所给 React 资料归纳可跨仓库复用的概念、关系、约束。
只用给定资料，不访问项目、工具或外部数据。不要添加业务实体、文件、选择器、测试、动作或项目示例。
返回 kind=result，text 是包含 terms、relations、constraints 三个字段的 JSON 字符串。
使用局部小写英文标识，不加命名空间。保留 required_ids 中的核心术语，可按资料添加其他概念。
每个术语只有 definition 和 sources。每个术语都要参与关系，至少给出一项约束，关系两端只能是本次术语。
每项 sources 引用 references 的键。用中文写清定义与规则，避免绝对化。不要提交映射、证据对象或版本。"""


def react_context() -> dict:
    """公共会话输入与仓库、任务内容、项目范围完全分离。"""
    return {
        "role": "domain_builder",
        "domain": "react",
        "metamodel": TEMPLATE,
        "required_ids": list(_CORE),
        "references": REACT_SOURCES,
    }


def react_fingerprint() -> str:
    """以模板、公共资料和构建指令为复用依据，避免每个项目重复生成公共本体。"""
    source = json.dumps([REACT_PROMPT, react_context()], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(source.encode()).hexdigest()


def ground_react(proposal: dict) -> dict:
    """把独立生成的 React 概念与公共资料绑定，发布前统一添加命名空间。

    Args:
        proposal: 无仓库工具的领域 Builder 提交的局部语义图。

    Returns:
        可以作为多个项目共同依赖的领域文档。

    Raises:
        ValueError: 来源不受信、概念缺失、关系跨界或混入了项目字段。
    """
    if not isinstance(proposal, dict) or proposal.keys() != {"terms", "relations", "constraints"}:
        raise ValueError("React 本体只能包含术语、关系和约束")
    evidence = {}

    def bind(item: dict, name: str) -> dict:
        """只接受提供的来源编号，禁止模型指定链接和项目证据。"""
        refs = item["sources"]
        if (
            not isinstance(refs, list)
            or not 1 <= len(refs) <= 8
            or not all(isinstance(ref, str) and ref in REACT_SOURCES for ref in refs)
        ):
            raise ValueError(f"{name} 缺少受信的 React 来源")
        sources = []
        for ref in sorted(set(refs)):
            key = "react:docs/" + ref
            evidence[key] = dict(REACT_SOURCES[ref])
            sources.append(key)
        return {**item, "sources": sources}

    graph = ground_graph(proposal, set(), bind, typed=False)
    terms = graph["terms"]
    if not set(_CORE) <= terms.keys() or not all(re.fullmatch("[a-z][a-z0-9_]*", k) for k in terms):
        raise ValueError("React 核心概念缺失或标识不规范")
    related = {edge[key] for edge in graph["relations"] if edge["from"] != edge["to"] for key in ("from", "to")}
    if related != terms.keys() or not graph["constraints"]:
        raise ValueError("React 概念必须参与关系，且需提供约束")
    graph["terms"] = {"react:" + name: value for name, value in terms.items()}
    for edge in graph["relations"]:
        edge["from"] = "react:" + edge["from"]
        edge["to"] = "react:" + edge["to"]
    for rule in graph["constraints"]:
        rule["term"] = "react:" + rule["term"]
    return {
        **graph,
        "metamodel": METAMODEL,
        "mappings": {},
        "evidence": evidence,
        "build_fingerprint": react_fingerprint(),
    }
