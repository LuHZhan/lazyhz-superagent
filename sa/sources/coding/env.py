"""按需从进程环境和项目 .env.local 读取 CODING 配置。"""

import re
from collections.abc import Mapping
from pathlib import Path


def _parse_value(name: str, value: str, number: int) -> str:
    """解析单个配置值，格式错误时不回显可能含有令牌的原文。

    Args:
        name: 需要读取的配置名。
        value: 等号右侧原文，可能包含引号或行尾注释。
        number: 配置文件行号，从 1 开始。

    Returns:
        去掉引号、注释和首尾空白的值。

    Raises:
        ValueError: 引号不匹配、含空字符或未加引号的令牌含空白。
    """
    match = re.fullmatch(r"""[ \t]*(?:"([^"]*)"|'([^']*)'|([^#'"]*?))[ \t]*(?:#.*)?""", value)
    if not match or "\x00" in value:
        raise ValueError(f".env.local 第 {number} 行的 {name} 格式无效。")
    bare = match.group(3)
    if name == "CODING_TOKEN" and bare and any(c.isspace() for c in bare.strip()):
        raise ValueError(f".env.local 第 {number} 行的 {name} 格式无效。")
    return next(part.strip() for part in match.groups() if part is not None)


def project_values(env: Mapping[str, str], project_root: Path, *names: str) -> dict[str, str]:
    """保留进程中非空的值，仅从项目文件补齐缺项，重复定义取最后一项。

    Args:
        env: 进程环境变量。
        project_root: 包含可选 .env.local 的项目根目录。
        names: 需要读取的配置名，其他条目不参与解析。

    Returns:
        按配置名索引的值，未配置的项保留空字符串。

    Raises:
        ValueError: 文件不是 UTF-8 或所需配置格式错误。
    """
    values = {name: env.get(name, "").strip() for name in names}
    missing = {name for name, value in values.items() if not value}
    if not missing:
        return values
    try:
        lines = (project_root / ".env.local").read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return values
    except UnicodeDecodeError:
        raise ValueError(".env.local 需要使用 UTF-8 编码。") from None

    for number, line in enumerate(lines, start=1):
        key, separator, value = line.partition("=")
        parts = key.split()
        if parts[:1] == ["export"]:
            parts = parts[1:]
        if len(parts) != 1 or parts[0] not in missing:
            continue
        name = parts[0]
        if not separator:
            raise ValueError(f".env.local 第 {number} 行的 {name} 格式无效。")
        values[name] = _parse_value(name, value, number)
    return values
