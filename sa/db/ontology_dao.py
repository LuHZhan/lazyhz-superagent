"""项目本体的不可变页面版本。读写和尝试记录共用调用方的 SQLite 事务。"""

import hashlib
import json
from sqlite3 import Connection

from ..ontology.versions import Definition
from .store import now


def list_versions(db: Connection, scope: str) -> dict[str, int]:
    """列出当前授权范围内每个页面的最新版本号。

    Args:
        db: 验证服务提供的数据库连接。
        scope: 项目、仓库、包和预设共同确定的隔离标识。

    Returns:
        按页面名索引的版本号，首次发布从 0 开始。
    """
    rows = db.execute(
        """SELECT screen, MAX(version) AS version FROM verification_ontology_versions
           WHERE scope=? GROUP BY screen ORDER BY screen""",
        (scope,),
    )
    return {row["screen"]: row["version"] for row in rows}


def read_version(db: Connection, scope: str, screen: str, version: int) -> tuple[str, Definition]:
    """读取固定版本并核对摘要，不在读取过程中换到更新的版本。

    Args:
        db: 验证服务提供的数据库连接。
        scope: 当前授权范围。
        screen: 选定的页面标记。
        version: 本次建模开始时记录的版本号。

    Returns:
        首次发布该版本的受测提交和页面定义。

    Raises:
        ValueError: 版本缺失或定义已损坏。
    """
    row = db.execute(
        """SELECT commit_id, definition_json, digest FROM verification_ontology_versions
           WHERE scope=? AND screen=? AND version=?""",
        (scope, screen, version),
    ).fetchone()
    if row is None or hashlib.sha256(row["definition_json"].encode()).hexdigest() != row["digest"]:
        raise ValueError("本体版本不存在或摘要不匹配")
    return row["commit_id"], json.loads(row["definition_json"])


def publish_page(
    db: Connection, scope: str, page: Definition, previous: int | None, commit_id: str, attempt: str,
) -> int:
    """按建模时看到的基线追加页面，内容相同的并发结果直接复用。

    Args:
        db: 持有本次发布事务的连接。
        scope: 当前授权范围。
        page: 已核验的页面与来源，不含验收条件或运行时取值。
        previous: 构建开始时的最新版本号，未建模时为 None。
        commit_id: 本次受测提交。
        attempt: 发布该版本的节点尝试。

    Returns:
        本次选定的不可变版本号。

    Raises:
        ValueError: 其他尝试已发布不同定义，需要重新核对。
    """
    screen = page["screen"]
    row = db.execute(
        """SELECT version FROM verification_ontology_versions
           WHERE scope=? AND screen=? ORDER BY version DESC LIMIT 1""",
        (scope, screen),
    ).fetchone()
    latest = row["version"] if row else None
    if latest is not None and read_version(db, scope, screen, latest)[1] == page:
        return latest
    if latest != previous:
        raise ValueError(f"页面 {screen} 已发布新版本，请重新核对本体")
    version = 0 if latest is None else latest + 1
    content = json.dumps(page, ensure_ascii=False, sort_keys=True, allow_nan=False)
    db.execute(
        """INSERT INTO verification_ontology_versions
           (scope, screen, version, commit_id, attempt_id, definition_json, digest, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (scope, screen, version, commit_id, attempt, content, hashlib.sha256(content.encode()).hexdigest(), now()),
    )
    return version
