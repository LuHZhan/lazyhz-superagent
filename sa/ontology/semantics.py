"""SA 共享的语义对象与按需检索。项目映射和来源不进入公共领域。"""

import re
from copy import deepcopy
from dataclasses import dataclass
from typing import TypedDict

from .metamodel import METAMODEL, ensure_business_link, ground_graph, valid_text
from .sources import SourceIndex, SourceLocation

DOMAIN_TERMS = {
    "react-native": {
        "view": "原生视图容器。布局范围、事件命中范围和无障碍树节点可能不同。",
        "pressable": "可响应按压的组件。核对 onPress、disabled 和父视图的事件分发。",
    },
    "android": {
        "resource_id": "界面树的 resource-id。以当前包和唯一匹配的节点为准。",
        "content_desc": "界面树的 content-desc。需注意本地化及同名控件。",
    },
    "web": {
        "element": "DOM 元素。核对实际挂载、可见性和事件监听位置。",
        "event": "浏览器事件。区分事件源与绑定监听器的元素。",
    },
    "editor": {
        "command": "修改编辑对象的命令。核对命令参数、撤销与持久化的边界。",
        "document": "编辑中的文档。内存内容与已保存版本需要分别确认。",
    },
    "testing": {
        "precondition": "执行触发操作前必须确认的可观测状态。",
        "oracle": "以独立的期望和本次观察判断结果的规则。",
    },
}


# 公共关系只引用同一领域的术语。对具体项目的断言必须另有项目证据。
DOMAIN_RULES = {
    "react-native": ("pressable", "can_contain", "view", "可点击性必须检查当前入口和组件禁用条件。"),
    "android": ("resource_id", "alternative_to", "content_desc", "定位需限定前台应用且只匹配一个可见节点。"),
    "web": ("event", "targets", "element", "区分事件的目标与注册监听器的元素。"),
    "editor": ("command", "updates", "document", "区分内存修改与持久化结果。"),
    "testing": ("precondition", "precedes", "oracle", "前提未成立时不能把缺失的结果当作验证通过。"),
}


DOMAIN_NAMES = ("react", *DOMAIN_TERMS)


def ensure_domains(names: list[str]) -> None:
    """禁止从项目输入引入未登记的公共领域。"""
    if (
        not isinstance(names, list)
        or not names
        or not all(isinstance(key, str) and key in DOMAIN_NAMES for key in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError("请选择不重复的已登记领域")


def build_domains(names: list[str], *, react: dict | None = None) -> dict[str, dict]:
    """组装已核对的 React 领域与其他已选平台定义。

    Args:
        names: 用户明确选择的领域名。
        react: 本轮生成或从已发布版本复用的 React 文档。

    Returns:
        可分别发布的领域定义。

    Raises:
        ValueError: 领域未登记、重复或未提供已构建的 React 领域。
    """
    ensure_domains(names)
    documents = {}
    for key in sorted(names):
        if key == "react":
            if react is None:
                raise ValueError("请先构建 React 领域本体")
            documents[key] = react
            continue
        source = f"{key}:catalog"
        subject, relation, target, rule = DOMAIN_RULES[key]
        subject, target = f"{key}:{subject}", f"{key}:{target}"
        documents[key] = {
            "metamodel": METAMODEL,
            "terms": {
                f"{key}:{name}": {"definition": text, "sources": [source]} for name, text in DOMAIN_TERMS[key].items()
            },
            "mappings": {},
            "constraints": [{"term": subject, "rule": rule, "sources": [source]}],
            "relations": [{"from": subject, "type": relation, "to": target, "sources": [source]}],
            "evidence": {source: {"catalog": key}},
        }
    return documents


def _matches_mapping(field: str, value: str, text: str) -> bool:
    """核对项目映射，排除前缀相似的标识和无关常量。

    Args:
        field: 映射类型。
        value: 待核对的精确值。
        text: 受信检索工具返回的片段。

    Returns:
        标识是否在此来源中完整出现。
    """
    if field == "symbol":
        return re.search(r"(?<![\w$])" + re.escape(value) + r"(?![\w$])", text) is not None
    token = value
    if field == "id" and ":" in value:
        package, _, token = value.partition(":id/")
        if not package or not token or ":" in token or "/" in token:
            return False
    if any(quote + item + quote in text for item in (token, value) for quote in ('"', "'", chr(96))):
        return True
    return field == "id" and re.search(r"(?:@\+?id/|\bR\.id\.)" + re.escape(token) + r"(?![\w.-])", text) is not None


def _get_framework_version(sources: SourceIndex, name: str, ref: str) -> str:
    """从候选引用的 package.json 命中行读取版本范围，拒绝其他文件中的同名声明。"""
    found = sources.resolve(name, [ref])
    path = found.locations[0]["path"]
    match = re.search(r'"' + re.escape(name) + r'"\s*:\s*"([^"\\]+)"', found.excerpts[0])
    if path.rsplit("/", 1)[-1] != "package.json" or not match or not valid_text(match[1], 100):
        raise ValueError(f"{name} 需要 package.json 中对应的版本声明")
    return match[1]


def _get_selector(name: str, mapping: object) -> tuple[str, str]:
    """核对映射只含一种定位方式和来源，返回可用于重复检查的键值对。"""
    if not isinstance(mapping, dict) or "sources" not in mapping or len(mapping) != 2:
        raise ValueError(f"{name} 需要一种映射和来源")
    (field,) = mapping.keys() - {"sources"}
    value = mapping[field]
    if field not in ("id", "description", "symbol") or not valid_text(value, 512):
        raise ValueError(f"{name} 的映射类型或标识无效")
    return field, value


def ground_project(proposal: dict, domains: dict[str, dict], sources: SourceIndex) -> dict:
    """将临时编号解析为独立证据对象，校验五类知识间的引用。

    Args:
        proposal: 不可信的完整项目候选。
        domains: 用户选择的受信领域。
        sources: 此次只读检索取得的来源。

    Returns:
        只有稳定标识、位置和摘要的项目知识，不保留原文片段。

    Raises:
        ValueError: 字段、引用、选择器或证据无效。
    """
    required = {"terms", "mappings", "relations", "constraints"}
    if not isinstance(proposal, dict) or not required <= proposal.keys() <= required | {"frameworks"}:
        raise ValueError("需要 terms、mappings、relations 和 constraints，可附带 frameworks 来源")
    mappings = proposal["mappings"]
    external = {term for domain in domains.values() for term in domain["terms"]}
    evidence: dict[str, SourceLocation] = {}

    def bind(item: dict, key: str, selector: str | None = None) -> dict:
        """核对本次来源，按位置去重，稳定编号不依赖模型检索顺序。"""
        found = sources.resolve(key, item["sources"])
        if selector and not any(_matches_mapping(selector, item[selector], text) for text in found.excerpts):
            raise ValueError(f"{key} 的映射没有对应的源码常量或符号")
        refs = []
        for loc in found.locations:
            ref = f"{loc['path']}#{loc['line']}"
            if evidence.setdefault(ref, loc) != loc:
                raise ValueError("同一来源出现不一致的文件摘要")
            refs.append(ref)
        return {**item, "sources": refs}

    graph = ground_graph(proposal, external, bind, typed="react" in domains)
    if not isinstance(mappings, dict) or not mappings.keys() <= graph["terms"].keys():
        raise ValueError("映射必须属于项目术语")
    if "react" in domains:
        ensure_business_link(graph)
    result = {**graph, "metamodel": METAMODEL, "mappings": {}, "evidence": evidence, "frameworks": {}}
    frameworks = proposal.get("frameworks", {})
    if not isinstance(frameworks, dict) or not frameworks.keys() <= domains.keys() & {"react", "react-native"}:
        raise ValueError("框架必须属于本次选择的领域")
    for name, ref in frameworks.items():
        version = _get_framework_version(sources, name, ref)
        result["frameworks"][name] = bind({"declared": version, "sources": [ref]}, name)
    selectors: set[tuple[str, str]] = set()
    for name, mapping in mappings.items():
        field, value = _get_selector(name, mapping)
        if (field, value) in selectors:
            raise ValueError(f"{name} 的映射重复")
        selectors.add((field, value))
        result["mappings"][name] = bind(mapping, name, field)
    if len({loc["path"] for loc in evidence.values()}) > 128:
        raise ValueError("单次维护最多引用 128 个源文件")
    return result


class KnowledgeManifest(TypedDict):
    """已发布项目的版本清单。只传递所依赖的领域版本和框架声明。"""

    metamodel: int
    version: int
    dependencies: dict[str, int]
    frameworks: dict[str, str]


@dataclass(frozen=True)
class SemanticSnapshot:
    """一次加载的精确依赖快照。通过查询方法返回副本。"""

    version: int
    commit: str
    project: dict
    domains: dict[str, dict]

    def manifest(self) -> KnowledgeManifest:
        """仅提供元模型、版本与依赖，避免把整个图写入 Prompt。"""
        frameworks = {key: entry["declared"] for key, entry in self.project["frameworks"].items()}
        return {
            "metamodel": METAMODEL,
            "version": self.version,
            "dependencies": dict(self.project["dependencies"]),
            "frameworks": frameworks,
        }

    def changed_sources(self, digests: dict[str, str]) -> list[str]:
        """列出摘要已改变或无法再读取的文件。"""
        return sorted({e["path"] for e in self.project["evidence"].values() if digests.get(e["path"]) != e["sha256"]})

    def browse(self, query: str) -> dict:
        """按术语、定义和映射检索，精确名称优先，空串列出所有可用标识。"""
        if not isinstance(query, str) or len(query) > 160 or not query.isprintable():
            raise ValueError("查询需要 160 字以内的单行文本")
        query = query.strip().casefold()
        matches = []
        for doc in [self.project, *self.domains.values()]:
            for key, term in doc["terms"].items():
                mapping = doc["mappings"].get(key, {})
                values = [key, term["definition"], *(v for k, v in mapping.items() if k != "sources")]
                if any(query in v.casefold() for v in values):
                    matches.append(key)
        matches.sort(key=lambda k: (k.casefold() != query, not k.casefold().startswith(query), k))
        return {"ids": matches}

    def resolve(self, key: str) -> dict:
        """按标识返回一个术语的一跳关系、约束、映射与所引用的证据。"""
        if not valid_text(key, 160):
            raise ValueError("需要术语标识")
        doc = self.domains.get(key.partition(":")[0], {}) if ":" in key else self.project
        if key not in doc.get("terms", {}):
            raise ValueError("术语不属于当前项目或依赖")
        term = doc["terms"][key]
        mapping = doc["mappings"].get(key)
        docs = [self.project] if doc is self.project else [self.project, doc]
        relations = [r for item in docs for r in item["relations"] if key in (r["from"], r["to"])]
        constraints = [c for item in docs for c in item["constraints"] if c["term"] == key]
        framework = self.project["frameworks"].get(key.partition(":")[0]) if ":" in key else None
        refs = {ref for item in [term, mapping, framework, *relations, *constraints] if item for ref in item["sources"]}
        locations = {**doc["evidence"], **self.project["evidence"]}
        return deepcopy(
            {
                "id": key,
                "term": term,
                "mapping": mapping,
                "framework": framework,
                "relations": relations,
                "constraints": constraints,
                "evidence": {ref: locations[ref] for ref in sorted(refs)},
            }
        )
