"""项目本体的公开接口。只描述知识和来源，具体动作由使用方授权、执行。"""

from .builder import build_ontology
from .model import Instance, Ontology, OntologyClass
from .semantics import SemanticSnapshot, build_domains, ground_project
from .sources import SourceIndex
from .versions import VersionCatalog

__all__ = [
    "Instance",
    "Ontology",
    "OntologyClass",
    "SemanticSnapshot",
    "SourceIndex",
    "VersionCatalog",
    "build_domains",
    "build_ontology",
    "ground_project",
]
