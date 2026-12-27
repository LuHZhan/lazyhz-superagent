"""本体的只读查询模型。声明、关联和动作名都独立于执行环境。"""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class OntologyClass:
    """展开继承后的类。槽类型为 bool 或目标类名，动作仅保留名称。"""

    name: str
    ancestors: frozenset[str]
    slots: Mapping[str, str]
    actions: frozenset[str]

    def is_a(self, class_name: str) -> bool:
        """判断实例能否用在要求指定类的关系中。

        Args:
            class_name: 关系槽声明的目标类名。

        Returns:
            当前类是否为目标类本身或其子类。
        """
        return self.name == class_name or class_name in self.ancestors


@dataclass(frozen=True)
class Instance:
    """实例指向已解析的类。关系槽通过名称引用同一本体中的实例。"""

    kind: OntologyClass
    relations: Mapping[str, str]
    label: str | None


@dataclass(frozen=True)
class Ontology:
    """按名称查询类和实例。属性声明可以跨任务复用，运行时观测由调用方保管。"""

    classes: Mapping[str, OntologyClass]
    instances: Mapping[str, Instance]
