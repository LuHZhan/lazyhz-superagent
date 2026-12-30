"""把不可信的类与实例声明构建为可查询的本体。先解继承，再校验关系。"""

import re
from graphlib import CycleError, TopologicalSorter
from types import MappingProxyType
from typing import TypedDict

from .model import Instance, Ontology, OntologyClass

_NAME = re.compile(r"[\w.-]{1,100}")


class ClassSpec(TypedDict, total=False):
    """本体类的原始声明，未展开继承。"""

    parent: str
    slots: dict[str, str]
    actions: list[str]


def _is_name(value: object) -> bool:
    """判断符号能否用作类、实例、槽或动作名。

    Args:
        value: 候选名称。

    Returns:
        名称是否为简短且无空白的标识符。
    """
    return isinstance(value, str) and _NAME.fullmatch(value) is not None


def _ensure_named_entries(entries: object, field: str) -> None:
    """确认一组声明或关联都按有效名称索引。

    Args:
        entries: 待核对的类、实例或槽声明。
        field: 错误提示中的业务字段。

    Raises:
        ValueError: 数据不是映射，或含有无效名称。
    """
    if not isinstance(entries, dict) or not all(_is_name(name) for name in entries):
        raise ValueError(f"{field} 必须按有效名称声明")


def _inheritance_order(specs: dict[str, ClassSpec]) -> tuple[str, ...]:
    """先检查父类是否存在，再按父类先于子类的顺序排列。

    Args:
        specs: 按名称索引的原始类声明。

    Returns:
        可以逐个展开继承的类名序列。

    Raises:
        ValueError: 声明不完整、父类未知或存在继承环。
    """
    parents = TopologicalSorter()
    for name, spec in specs.items():
        if name == "bool":
            raise ValueError("本体类名无效，bool 保留给布尔属性")
        if not isinstance(spec, dict) or spec.keys() - {"parent", "slots", "actions"}:
            raise ValueError(f"{name} 类字段无效")
        if "parent" not in spec:
            parents.add(name)
            continue
        parent = spec["parent"]
        if not _is_name(parent) or parent not in specs:
            raise ValueError(f"{name} 引用了未知父类")
        parents.add(name, parent)
    try:
        return tuple(parents.static_order())
    except CycleError as error:
        raise ValueError("本体类继承存在循环") from error


def _build_classes(specs: dict[str, ClassSpec]) -> dict[str, OntologyClass]:
    """展开单继承。槽可以引用尚未展开的类，不能改变继承来的取值类型。

    Args:
        specs: 候选类及其槽、动作和父类。

    Returns:
        包含继承槽、动作和祖先的类索引。

    Raises:
        ValueError: 槽类型、继承约束或动作声明无效。
    """
    classes = {}
    for name in _inheritance_order(specs):
        spec = specs[name]
        parent = classes.get(spec.get("parent"))
        slots = spec.get("slots", {})
        _ensure_named_entries(slots, f"{name} 的槽")
        for slot, value_type in slots.items():
            if not isinstance(value_type, str) or (value_type != "bool" and value_type not in specs):
                raise ValueError(f"{name}.{slot} 缺少有效的槽类型")
            if parent and slot in parent.slots and parent.slots[slot] != value_type:
                raise ValueError(f"{name}.{slot} 不能改变继承的槽类型")

        actions = spec.get("actions", [])
        if not isinstance(actions, list) or not all(_is_name(action) for action in actions):
            raise ValueError(f"{name} 需要动作名称列表")
        if len(set(actions)) != len(actions):
            raise ValueError(f"{name} 的动作声明重复")

        inherited_slots = dict(parent.slots) if parent else {}
        inherited_slots.update(slots)
        classes[name] = OntologyClass(
            name=name,
            ancestors=parent.ancestors | {parent.name} if parent else frozenset(),
            slots=MappingProxyType(inherited_slots),
            actions=parent.actions.union(actions) if parent else frozenset(actions),
        )
    return classes


def _build_instances(
    specs: dict[str, object],
    classes: dict[str, OntologyClass],
) -> dict[str, Instance]:
    """先登记所有实例，再检查单值关系，允许同一本体内的前向引用。

    Args:
        specs: 只含类名、可选业务名和关系槽的实例声明。
        classes: 已完成继承解析的类索引。

    Returns:
        实例名称到只读实例的映射。

    Raises:
        ValueError: 类或实例不存在、槽未声明、关系目标类型不符，或试图预填观测值。
    """
    instances: dict[str, Instance] = {}
    for name, spec in specs.items():
        if not isinstance(spec, dict) or spec.keys() - {"class", "label", "slots"}:
            raise ValueError(f"{name} 实例字段无效")
        class_name = spec.get("class")
        if not isinstance(class_name, str) or class_name not in classes:
            raise ValueError(f"{name} 引用了未知类")
        label = spec.get("label")
        if "label" in spec and (not isinstance(label, str) or not label.strip() or len(label) > 100):
            raise ValueError(f"{name} 业务名称无效")
        relations = spec.get("slots", {})
        _ensure_named_entries(relations, f"{name} 的关联")
        instances[name] = Instance(classes[class_name], MappingProxyType(dict(relations)), label)

    _ensure_valid_relations(instances)
    return instances


def _ensure_valid_relations(instances: dict[str, Instance]) -> None:
    """在所有实例登记完毕后按槽声明校验目标，允许前向引用。

    Args:
        instances: 具有完整类信息的实例索引。

    Raises:
        ValueError: 预填了观测值、关系槽未声明、目标不存在或类型不符。
    """
    for name, instance in instances.items():
        for slot, target in instance.relations.items():
            target_class = instance.kind.slots.get(slot)
            if not target_class or target_class == "bool":
                raise ValueError(f"{name}.{slot} 只能填写已声明的关系，不能预填实测值")
            if not isinstance(target, str) or target not in instances:
                raise ValueError(f"{name}.{slot} 必须指向一个已登记的实例")
            if not instances[target].kind.is_a(target_class):
                raise ValueError(f"{name}.{slot} 关联类型不符，需要 {target_class} 实例")


def build_ontology(classes: dict[str, ClassSpec], instances: dict[str, object]) -> Ontology:
    """构建与输入分离的只读本体。动作只声明名称，使用方决定如何解释和授权。

    Args:
        classes: 类名到 parent、slots 和 actions 声明的映射。
        instances: 实例名到 class、label 和关系 slots 的映射。

    Returns:
        可按名称直接查询的类与实例，保留继承后的约束。

    Raises:
        ValueError: 声明、继承或实例关联不满足约束。
    """
    _ensure_named_entries(classes, "本体类")
    _ensure_named_entries(instances, "本体实例")
    if not classes:
        raise ValueError("本体需要类定义")
    types = _build_classes(classes)
    objects = _build_instances(instances, types)
    return Ontology(MappingProxyType(types), MappingProxyType(objects))
