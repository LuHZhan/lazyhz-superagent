"""本次建模可见的版本与复核结果。读取文件和持久化版本由调用方负责。"""

from collections.abc import Callable
from copy import deepcopy
from types import MappingProxyType
from typing import NotRequired, TypedDict

from .builder import ClassSpec
from .sources import SourceLocation


class _InstanceEvidence(TypedDict):
    sources: list[SourceLocation]
    id: NotRequired[str]
    description: NotRequired[str]
    label: NotRequired[str]
    slots: NotRequired[dict[str, str | bool]]


class Definition(TypedDict):
    """持久化本体中用于复核的字段，返回调用方时保留完整定义。"""

    screen: str
    classes: dict[str, ClassSpec]
    instances: dict[str, _InstanceEvidence]


class VersionCatalog:
    """固定构建开始时的版本号，只提供经本次来源复核的定义。"""

    def __init__(self, versions: dict[str, int], commit: str) -> None:
        """固定候选版本和需要与之比对的源码提交。

        Args:
            versions: 当前项目可见的定义名称及版本号。
            commit: 本次建模所依据的源码提交。
        """
        self.versions = MappingProxyType(dict(versions))
        self.commit = commit
        self._verified: dict[str, Definition] = {}

    def review(
        self,
        name: str,
        definition: Definition,
        source_commit: str,
        read_digests: Callable[[list[str]], dict[str, str]],
    ) -> list[str]:
        """复核同一版本的全部来源。重新复核时立即撤销此前的可用状态。

        Args:
            name: 当前版本目录中的定义名称。
            definition: 存储层从固定版本读取的定义。
            source_commit: 发布该版本时引用的源码提交。
            read_digests: 通过调用方的授权读取当前文件摘要，缺失文件不返回。

        Returns:
            发生变化或消失的来源路径。空列表表示该版本可用。

        Raises:
            ValueError: 名称不属于本次版本目录。
        """
        if name not in self.versions:
            raise ValueError("当前项目没有该本体定义")
        self._verified.pop(name, None)
        if source_commit != self.commit:
            expected: dict[str, str] = {}
            for instance in definition["instances"].values():
                for source in instance["sources"]:
                    expected[source["path"]] = source["sha256"]
            actual = read_digests(list(expected))
            changed = [path for path, digest in expected.items() if actual.get(path) != digest]
            if changed:
                return changed
        self._verified[name] = deepcopy(definition)
        return []

    def get_verified(self, name: str, version: int) -> Definition:
        """按确切版本取回副本，防止调用方改写后续复用的内容。

        Args:
            name: 已复核的定义名称。
            version: 需要复用的版本号，从零开始。

        Returns:
            通过本次复核的定义副本。

        Raises:
            ValueError: 未经复核、已失效或版本号不匹配。
        """
        if name not in self._verified or type(version) is not int or version != self.versions[name]:
            raise ValueError("只能引用本次已复核的本体版本")
        return deepcopy(self._verified[name])
