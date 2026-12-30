"""用临时 SQLite 库验证清单版本、明细和旧库升级。"""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from sa.db import verification_dao as records
from sa.db.store import Store
from sa.db.task_views import _verification_progress

OLD_TABLE = """
CREATE TABLE task_acceptance_criteria (
    task_id TEXT REFERENCES tasks(id) ON DELETE CASCADE, id TEXT, description TEXT NOT NULL,
    status TEXT NOT NULL, revision INTEGER NOT NULL, confirmed_at TEXT, position INTEGER NOT NULL,
    PRIMARY KEY(task_id,id)
)
"""
FIRST = "2026-01-01T00:00:00+00:00"
LAST = "2026-01-01T00:00:01+00:00"


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        """每项测试使用独立数据目录。"""
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        self.path = self.root / "tasks.sqlite3"
        with closing(Store(self.root)) as store, store.transaction() as db:
            db.executemany(
                """
                INSERT INTO tasks(id,source,source_instance,issue,title,instruction,description,stage,status)
                VALUES(?,'local','demo','1','任务','验证','','work','completed')
            """,
                [("task",), ("draft",), ("empty",)],
            )

    def _create_legacy(self, rows):
        """在临时库中重建旧版清单表和一份已有历史证据的运行。

        Args:
            rows: 按旧表顺序排列的验收项。
        """
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE task_acceptance_criteria")
            db.execute("DROP TABLE task_acceptance_sets")
            db.execute(OLD_TABLE)
            db.executemany("INSERT INTO task_acceptance_criteria VALUES(?,?,?,?,?,?,?)", rows)
            context = {"acceptance_criteria": [{"id": "AC-1", "description": "原文"}], "supplements": []}
            db.execute(
                """
                INSERT INTO verification_runs(id,task_id,plan_revision,criteria_revision,plan_snapshot_json,
                                              repo_commits_json,context_json,status,started_at)
                VALUES('run','task',0,5,'[]','{}',?,'verified',?)
            """,
                (json.dumps(context), FIRST),
            )
            db.execute(
                """
                INSERT INTO verification_artifacts(id,task_id,run_id,commit_id,kind,mime_type,content,digest,created_at)
                VALUES('proof','task','run','{}','report','text/plain',?,'digest',?)
            """,
                (b"original", FIRST),
            )
            db.execute("PRAGMA user_version=6")

    def test_guidance_migration(self) -> None:
        """v7 旧清单原样升级，新标注可保存、重启和转移，修改描述则失效。"""
        with closing(Store(self.root)) as store, store.transaction() as db:
            records.confirm_criteria(db, "task", [{"description": "原文"}])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE task_acceptance_criteria DROP COLUMN guidance_json")
            db.execute("PRAGMA user_version=7")
        hint = {"methods": ["human"], "gap": "不支持线宽测量"}
        with closing(Store(self.root)) as store, store.transaction() as db:
            self.assertEqual(records.get_criteria(db, "task"), ([{"id": "AC-1", "description": "原文"}], 1, True))
            records.save_criteria_draft(db, "draft", [{"description": "线宽一致", "guidance": hint}])
            records.transfer_draft(db, "draft", "empty")
        with closing(Store(self.root)) as store, store.transaction() as db:
            items, revision, _ = records.get_criteria(db, "empty")
            self.assertEqual(items[0]["guidance"], hint)
            items[0]["description"] = "改后"
            records.confirm_criteria(db, "empty", items, revision=revision)
            self.assertNotIn("guidance", records.get_criteria(db, "empty")[0][0])

    def test_spec_migration(self) -> None:
        """升级 v8 保留旧确认状态，验收规格随任务持久化并拒绝无效覆盖。"""
        with closing(Store(self.root)) as store, store.transaction() as db:
            records.confirm_criteria(db, "task", [{"description": "按返回键关闭面板"}])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE task_acceptance_criteria DROP COLUMN vac_json")
            db.execute("DROP TABLE ontology_versions")
            db.execute("PRAGMA user_version=8")
        spec = {
            "step_id": "app:android",
            "screen": "root",
            "target": "panel",
            "prepare": [],
            "trigger": {"action": "back", "target": "panel"},
            "property": "visible",
            "expected": False,
        }
        with closing(Store(self.root)) as store, store.transaction() as db:
            items, revision, confirmed = records.get_criteria(db, "task")
            self.assertTrue(confirmed)
            self.assertNotIn("vac", items[0])
            self.assertEqual(db.execute("SELECT count(*) FROM ontology_versions").fetchone()[0], 0)
            items[0]["vac"] = spec
            records.confirm_criteria(db, "task", items, revision=revision)
        with closing(Store(self.root)) as store, store.transaction() as db:
            self.assertEqual(records.get_criteria(db, "task"), (items, revision + 1, True))
            with self.assertRaisesRegex(ValueError, "规格"):
                records.confirm_criteria(db, "task", [{**items[0], "vac": {**spec, "expected": 0}}])
            self.assertEqual(records.get_criteria(db, "task"), (items, revision + 1, True))

    def test_worker_and_vac_upgrades(self) -> None:
        """v10 补充规格列，v9 保留已有规格，两条路径均可重复打开。"""
        spec = {
            "step_id": "app:android",
            "screen": "root",
            "target": "panel",
            "prepare": [],
            "trigger": {"action": "back", "target": "panel"},
            "property": "visible",
            "expected": False,
        }
        with closing(Store(self.root)) as store, store.transaction() as db:
            records.confirm_criteria(db, "task", [{"description": "按返回键关闭面板"}])
            db.execute("UPDATE tasks SET worker_type_id='local-agent',worker_config_id='saved' WHERE id='task'")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("ALTER TABLE task_acceptance_criteria DROP COLUMN vac_json")
            db.execute("DROP TABLE ontology_versions")
            db.execute("PRAGMA user_version=10")
        with closing(Store(self.root)) as store, store.transaction() as db:
            items, rev, confirmed = records.get_criteria(db, "task")
            self.assertTrue(confirmed)
            self.assertNotIn("vac", items[0])
            worker = db.execute("SELECT worker_type_id,worker_config_id FROM tasks WHERE id='task'").fetchone()
            self.assertEqual(tuple(worker), ("local-agent", "saved"))
            items[0]["vac"] = spec
            records.confirm_criteria(db, "task", items, revision=rev)
        with closing(sqlite3.connect(self.path)) as db, db:
            for field in ("worker_type_id", "worker_config_id", "worker_type_name"):
                db.execute(f"ALTER TABLE tasks DROP COLUMN {field}")
            db.execute("PRAGMA user_version=9")
        for _ in range(2):
            with closing(Store(self.root)) as store, store.transaction() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 11)
                self.assertEqual(records.get_criteria(db, "task"), (items, rev + 1, True))
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertTrue(db.execute("SELECT worker_type_id FROM tasks WHERE id='task'").fetchone()[0])

    def test_migrate_history(self):
        """确认时间只看有效项，版本包含删除项，重启不修改历史快照。"""
        self._create_legacy(
            [
                ("task", "AC-1", "原文", "confirmed", 4, FIRST, 1),
                ("task", "AC-2", "第二项", "confirmed", 4, LAST, 0),
                ("task", "AC-7", "旧项", "deleted", 5, "2026-02-01", 9),
                ("draft", "AC-1", "已确认", "confirmed", 1, FIRST, 0),
                ("draft", "AC-2", "草稿", "draft", 2, None, 1),
                ("empty", "AC-1", "已删", "deleted", 3, FIRST, 0),
            ]
        )
        for _ in range(2):
            with closing(Store(self.root)) as store, store.transaction() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 11)
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                items, revision, confirmed = records.get_criteria(db, "task")
                self.assertEqual([item["id"] for item in items], ["AC-2", "AC-1"])
                self.assertEqual((revision, confirmed), (5, True))
                details = db.execute("""
                    SELECT id, "index", deleted FROM task_acceptance_criteria WHERE task_id='task' ORDER BY id
                """)
                self.assertEqual([tuple(row) for row in details], [("AC-1", 1, 0), ("AC-2", 0, 0), ("AC-7", 9, 1)])
                stamp = db.execute("SELECT confirmed_at FROM task_acceptance_sets WHERE task_id='task'").fetchone()
                self.assertEqual(stamp[0], LAST)
                self.assertEqual(records.get_criteria(db, "draft")[1:], (2, False))
                self.assertEqual(records.get_criteria(db, "empty"), ([], 3, False))
                self.assertEqual(_verification_progress(db, "task")["status"], "verified")
                self.assertFalse(records.build_verification_snapshot(db, "task")["run"]["stale"])

        with closing(Store(self.root)) as store, store.transaction() as db:
            records.save_criteria_draft(db, "task", [{"description": "新增"}], revision=5)
            self.assertEqual(records.get_criteria(db, "task"), ([{"id": "AC-8", "description": "新增"}], 6, False))
            self.assertIsNone(_verification_progress(db, "task"))
            run = records.build_verification_snapshot(db, "task", "run")["run"]
            self.assertTrue(run["stale"])
            self.assertEqual(run["criteria"], [{"id": "AC-1", "description": "原文"}])
            self.assertEqual(records.read_artifact(db, "task", "proof")["content"], b"original")

    def test_migration_rollback(self):
        """旧版允许的空 ID 会导致复制失败，原表和版本必须一起回滚。"""
        self._create_legacy([("task", None, "原文", "draft", 2, None, 0)])
        with self.assertRaises(sqlite3.IntegrityError):
            Store(self.root)
        with closing(sqlite3.connect(self.path)) as db, db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertEqual(
                db.execute("SELECT description, position FROM task_acceptance_criteria").fetchall(), [("原文", 0)]
            )
            self.assertFalse(db.execute("PRAGMA table_info(task_acceptance_sets)").fetchall())
            db.execute("UPDATE task_acceptance_criteria SET id='AC-1'")
        with closing(Store(self.root)) as store, store.transaction() as db:
            self.assertEqual(records.get_criteria(db, "task")[1:], (2, False))

    def test_missing_confirmation(self):
        """确认时间缺失时停止升级，不能凭空补上当前时间。"""
        self._create_legacy([("task", "AC-1", "原文", "confirmed", 2, None, 0)])
        with self.assertRaisesRegex(ValueError, "确认时间异常"):
            Store(self.root)

    def test_transfer_draft(self) -> None:
        """草稿只复制到从未保存的目标清单，用户主动清空后不得重新填入。"""
        with closing(Store(self.root)) as store, store.transaction() as db:
            records.confirm_criteria(db, "draft", [{"description": "原文"}])
            records.transfer_draft(db, "draft", "task")
            self.assertEqual(records.get_criteria(db, "task"), ([{"id": "AC-1", "description": "原文"}], 1, False))

            records.save_criteria_draft(db, "task", [], revision=1)
            records.transfer_draft(db, "draft", "task")
            self.assertEqual(records.get_criteria(db, "task"), ([], 2, False))

    def test_save_checklist(self):
        """覆盖重排、冲突、清空、重新添加和删除任务时的级联清理。"""
        with closing(Store(self.root)) as store, store.transaction() as db:
            self.assertEqual(records.get_criteria(db, "task"), ([], 0, False))
            records.save_criteria_draft(db, "task", [{"description": "甲"}, {"description": "乙"}], revision=0)
            items, revision, confirmed = records.get_criteria(db, "task")
            self.assertEqual((revision, confirmed), (1, False))
            items.reverse()
            with self.assertRaisesRegex(ValueError, "1–100 条验收条件"):
                records.confirm_criteria(db, "task", [], revision=1)
            records.confirm_criteria(db, "task", items, revision=1)
            indices = db.execute('SELECT "index" FROM task_acceptance_criteria WHERE task_id=? ORDER BY id', ("task",))
            self.assertEqual([row[0] for row in indices], [1, 0])
            with self.assertRaisesRegex(ValueError, "清单已有更新"):
                records.save_criteria_draft(db, "task", [], revision=1)
            self.assertEqual(records.get_criteria(db, "task"), (items, 2, True))
            records.save_criteria_draft(db, "task", [], revision=2)
            self.assertEqual(records.get_criteria(db, "task"), ([], 3, False))
            with self.assertRaisesRegex(ValueError, "ID 不存在"):
                records.save_criteria_draft(db, "task", items, revision=3)
            records.save_criteria_draft(db, "task", [{"description": "丙"}], revision=3)
            self.assertEqual(records.get_criteria(db, "task"), ([{"id": "AC-3", "description": "丙"}], 4, False))
            db.execute("DELETE FROM tasks WHERE id='task'")
            self.assertEqual(records.get_criteria(db, "task"), ([], 0, False))
            self.assertFalse(db.execute("SELECT 1 FROM task_acceptance_criteria").fetchall())
