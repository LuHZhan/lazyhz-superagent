"""一次建模使用的来源索引。临时引用和原文只在本次构建期间有效。"""

from dataclasses import dataclass
from typing import TypedDict


class SourceLocation(TypedDict):
    """可持久化并用源码提交复核的证据位置。"""

    path: str
    line: int
    sha256: str


class SearchHit(SourceLocation):
    """本次检索返回的证据及原文片段。"""

    excerpt: str


class SourceReference(TypedDict):
    """建模时展示的临时引用，不暴露内部摘要。"""

    ref: str
    path: str
    line: int
    excerpt: str


@dataclass(frozen=True)
class SourceEvidence:
    """片段供使用方核对语义，只有去重后的文件位置和摘要进入持久化定义。"""

    excerpts: tuple[str, ...]
    locations: list[SourceLocation]


class SourceIndex:
    """根据实际检索结果分配编号，禁止用外部传入的文件位置替代本次证据。"""

    def __init__(self) -> None:
        """新建不与其他构建共享的索引。"""
        self._hits: dict[str, SearchHit] = {}

    def add_hits(self, hits: list[SearchHit]) -> list[SourceReference]:
        """登记一次检索的命中，每次调用接续已有编号。

        Args:
            hits: 受信检索器返回的路径、行号、内容摘要和片段。

        Returns:
            供建模者引用的编号和上下文，摘要由索引保管。
        """
        references: list[SourceReference] = []
        for hit in hits:
            ref = f"S{len(self._hits) + 1}"
            self._hits[ref] = hit.copy()
            references.append(
                {
                    "ref": ref,
                    "path": hit["path"],
                    "line": hit["line"],
                    "excerpt": hit["excerpt"],
                }
            )
        return references

    def resolve(self, name: str, refs: list[str]) -> SourceEvidence:
        """把实例的临时引用解析为独立的证据。同一行的多次命中只留一个位置。

        Args:
            name: 依赖这组来源的实例名称。
            refs: 建模者为此实例提供的证据编号。

        Returns:
            待核对的上下文与按路径、行号和摘要排序的位置。

        Raises:
            ValueError: 引用为空、数量超限或编号不属于本次建模。
        """
        if not isinstance(refs, list) or not 1 <= len(refs) <= 8:
            raise ValueError(f"{name} 需要 1–8 个来源编号")
        if not all(isinstance(ref, str) and ref in self._hits for ref in refs):
            raise ValueError(f"{name} 缺少本次源码证据")
        hits = [self._hits[ref] for ref in refs]
        locations = {(hit["path"], hit["line"], hit["sha256"]) for hit in hits}
        return SourceEvidence(
            excerpts=tuple(hit["excerpt"] for hit in hits),
            locations=[{"path": path, "line": line, "sha256": digest} for path, line, digest in sorted(locations)],
        )
