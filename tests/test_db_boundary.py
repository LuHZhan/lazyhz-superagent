"""防止数据库访问代码重新散落到业务模块。"""

import ast
import re
import unittest
from pathlib import Path


class DatabaseBoundaryTest(unittest.TestCase):
    def test_sql_boundary(self):
        """检查 SQL 字面量，避免把 Worker 和 Docker 的 execute 调用误判为数据库访问。"""
        root = Path(__file__).resolve().parents[1] / "sa"
        sql = re.compile(
            r"^\s*(?:SELECT\s+.+?\s+FROM|INSERT(?:\s+OR\s+\w+)?\s+INTO|DELETE\s+FROM|"
            r"UPDATE\s+\w+\s+SET|CREATE\s+(?:UNIQUE\s+)?(?:TABLE|INDEX)|ALTER\s+TABLE)\b",
            re.I | re.S,
        )
        for path in root.rglob("*.py"):
            if path.is_relative_to(root / "db"):
                continue
            name = path.relative_to(root)
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(name))):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"execute", "executemany", "executescript"}
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in {"db", "connection"}
                ):
                    self.fail(f"{name}:{node.lineno} 应通过 DAO 访问数据库")
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and sql.match(node.value):
                    self.fail(f"{name}:{node.lineno} 的 SQL 应移入 sa/db/，请检查 {node.value[:60]!r}")
