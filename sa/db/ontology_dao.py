"""SA 公共知识版本。由调用方持有短事务，项目版本固定领域依赖。"""

import hashlib
import json
from sqlite3 import Connection

from ..ontology.semantics import METAMODEL, SemanticSnapshot
from .store import now


def get_latest(db: Connection, kind: str, scope: str) -> int | None:
    """读取指定领域或仓库的最新版本，尚未初始化时返回 None。"""
    return db.execute(
        "SELECT MAX(version) FROM ontology_versions WHERE kind=? AND scope=?",
        (kind, scope),
    ).fetchone()[0]


def read_version(db: Connection, kind: str, scope: str, version: int) -> dict:
    """核对摘要、归属和元模型，禁止静默换用其他版本。

    Args:
        db: 持有本次读事务的连接。
        kind: domain 或 project。
        scope: SA 确定的领域名或仓库隔离键。
        version: 固定的精确版本。

    Returns:
        发布内容和初次发布时的来源提交。

    Raises:
        ValueError: 版本丢失、损坏或不兼容。
    """
    if type(version) is not int or version < 1:
        raise ValueError("无效的知识版本")
    row = db.execute(
        "SELECT content,digest FROM ontology_versions WHERE kind=? AND scope=? AND version=?",
        (kind, scope, version),
    ).fetchone()
    if row is None or hashlib.sha256(row[0].encode()).hexdigest() != row[1]:
        raise ValueError("知识版本不存在或摘要不匹配")
    data = json.loads(row[0])
    if (data["kind"], data["scope"], data["version"], data["document"]["metamodel"]) != (
        kind,
        scope,
        version,
        METAMODEL,
    ):
        raise ValueError("知识版本归属或元模型不匹配")
    return data


def publish_version(
    db: Connection,
    kind: str,
    scope: str,
    document: dict,
    previous: int | None,
    commit: str = "",
) -> int:
    """按已读取的基线追加版本，内容完全相同时并发复用。

    Args:
        db: 持有发布事务的连接。
        kind: domain 或 project。
        scope: 领域名或受信隔离键。
        document: 已核对来源和引用的完整定义。
        previous: 开始构建时的版本，首次为 None。
        commit: 项目源码提交，领域无需提交。

    Returns:
        发布或复用的版本号。

    Raises:
        ValueError: 基线已改变或旧版本损坏。
    """
    latest = get_latest(db, kind, scope)
    if latest is not None and read_version(db, kind, scope, latest)["document"] == document:
        return latest
    if previous != latest:
        raise ValueError("已发布不同的知识版本，请刷新后重新维护")
    version = (latest or 0) + 1
    content = json.dumps(
        {"kind": kind, "scope": scope, "version": version, "document": document, "commit": commit},
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
    )
    db.execute(
        "INSERT INTO ontology_versions(kind,scope,version,content,digest,created_at) VALUES(?,?,?,?,?,?)",
        (kind, scope, version, content, hashlib.sha256(content.encode()).hexdigest(), now()),
    )
    return version


def publish_domains(db: Connection, documents: dict[str, dict], baselines: dict[str, int | None]) -> dict[str, int]:
    """从受信目录发布领域版本，不修改任何项目的已固定依赖。

    Args:
        db: 本次发布的事务。
        documents: 按领域名索引、由平台生成的定义。
        baselines: 用户看到或 Builder 开始前读取的版本，未发布时为 None。

    Returns:
        可由项目显式绑定的版本。

    Raises:
        ValueError: 基线缺失、格式不符或并发发布了不同定义。
    """
    if (
        not isinstance(baselines, dict)
        or baselines.keys() != documents.keys()
        or any(n is not None and (type(n) is not int or n < 1) for n in baselines.values())
    ):
        raise ValueError("请核对所选领域的基线版本")
    versions: dict[str, int] = {}
    for name, document in documents.items():
        versions[name] = publish_version(db, "domain", name, document, baselines[name])
    return versions


def load_snapshot(db: Connection, scope: str, version: int) -> SemanticSnapshot:
    """只加载指定项目版本及其显式依赖，各领域更新不影响已发布的项目。"""
    data = read_version(db, "project", scope, version)
    project = data["document"]
    domains = {
        key: read_version(db, "domain", key, number)["document"] for key, number in project["dependencies"].items()
    }
    return SemanticSnapshot(version, data["commit"], project, domains)
