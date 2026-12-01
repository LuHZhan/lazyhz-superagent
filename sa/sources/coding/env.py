"""Resolve the requested CODING settings from the process and project .env.local."""

import re
from collections.abc import Mapping
from pathlib import Path


def project_values(env: Mapping[str, str], project_root: Path, *names: str) -> dict[str, str]:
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
        match = re.fullmatch(r"""[ \t]*(?:"([^"]*)"|'([^']*)'|([^#'"]*?))[ \t]*(?:#.*)?""", value)
        if not separator or not match or "\x00" in value:
            raise ValueError(f".env.local 第 {number} 行的 {name} 格式无效。")
        bare = match.group(3)
        if name == "CODING_TOKEN" and bare and any(c.isspace() for c in bare.strip()):
            raise ValueError(f".env.local 第 {number} 行的 {name} 格式无效。")
        values[name] = next(part.strip() for part in match.groups() if part is not None)
    return values
