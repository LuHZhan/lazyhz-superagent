"""脱离测试系统构建一份图书目录，验证本体的独立性与来源复核。"""

import ast
import sys
import unittest
from copy import deepcopy
from importlib.util import resolve_name
from pathlib import Path
from unittest.mock import Mock

from sa.ontology import SourceIndex, VersionCatalog, build_ontology

ROOT = Path(__file__).resolve().parents[1]


def _list_imports(path: Path) -> list[str]:
    """解析绝对与相对导入，包含类型检查和函数体内的依赖。

    Args:
        path: 本地模块的 Python 源文件。

    Returns:
        按完整包名表示的导入项。
    """
    package = ".".join(path.parent.relative_to(ROOT).parts)
    imports = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf8"))):
        if isinstance(node, ast.Import):
            imports.extend(item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            imports.extend(f"{base}.{item.name}" for item in node.names)
    return imports


class DependencyTests(unittest.TestCase):
    """两个模块通过验证层协作，不能反向导入验证流程或彼此。"""

    def test_module_boundaries(self) -> None:
        """本体只能依赖标准库和包内代码，执行器不能依赖本体或其适配层。"""
        for folder in ("ontology", "vac"):
            for path in (ROOT / "sa" / folder).rglob("*.py"):
                for target in _list_imports(path):
                    with self.subTest(module=path.name, target=target):
                        if folder == "ontology":
                            self.assertTrue(
                                target == "sa.ontology"
                                or target.startswith("sa.ontology.")
                                or target.split(".")[0] in sys.stdlib_module_names
                            )
                        else:
                            self.assertNotIn(".".join(target.split(".")[:2]), {"sa.ontology", "sa.verification"})


class OntologyTests(unittest.TestCase):
    """通过非界面对象检查类、槽、实例和动作声明。"""

    def setUp(self) -> None:
        """故意让子类与引用者排在父类和被引用者之前。"""
        self.classes = {
            "Book": {"parent": "Publication", "slots": {"author": "Person"}, "actions": ["reserve"]},
            "Publication": {"slots": {"available": "bool"}, "actions": ["lend"]},
            "Writer": {"parent": "Person"},
            "Person": {},
        }
        self.instances = {
            "novel": {"class": "Book", "label": "小说", "slots": {"author": "writer"}},
            "writer": {"class": "Writer"},
        }

    def test_inheritance_and_relations(self) -> None:
        """子类继承属性与动作，引用允许指向目标类的子类实例。"""
        model = build_ontology(self.classes, self.instances)
        novel = model.instances["novel"]
        self.assertIs(novel.kind, model.classes["Book"])
        self.assertEqual(novel.label, "小说")
        self.assertEqual(novel.kind.slots, {"available": "bool", "author": "Person"})
        self.assertEqual(novel.kind.actions, {"lend", "reserve"})
        author = model.instances[novel.relations["author"]]
        self.assertEqual(author.kind.name, "Writer")
        self.assertTrue(author.kind.is_a("Person"))
        self.assertTrue(author.kind.is_a("Writer"))
        self.assertFalse(author.kind.is_a("Book"))

    def test_read_only_model(self) -> None:
        """原始声明和查询者都不能篡改已经核对的结果。"""
        model = build_ontology(self.classes, self.instances)
        self.classes["Book"]["slots"].clear()
        self.classes["Publication"]["actions"].clear()
        self.instances["novel"]["slots"].clear()
        book = model.instances["novel"]
        self.assertEqual(book.kind.slots["author"], "Person")
        self.assertEqual(book.relations["author"], "writer")
        self.assertIn("lend", book.kind.actions)
        for entries in (model.classes, model.instances, book.kind.slots, book.relations):
            with self.subTest(entries=entries), self.assertRaises(TypeError):
                entries["injected"] = "other"

    def test_invalid_classes(self) -> None:
        """拒绝循环、未知引用、槽类型冲突、保留名称和非声明式动作。"""
        for change in [
            {"parent": "Book"},
            {"parent": "Missing"},
            {"parent": []},
            {"slots": {"available": "Person"}},
            {"slots": {"author": "Missing"}},
            {"actions": ["lend", "lend"]},
            {"actions": [{"run": "other"}]},
        ]:
            classes = deepcopy(self.classes)
            classes["Book"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                build_ontology(classes, self.instances)
        with self.assertRaisesRegex(ValueError, "保留"):
            build_ontology({"bool": {}}, {})

    def test_invalid_instances(self) -> None:
        """关系必须是单个匹配的实例，外部绑定和运行时观测不能混入声明。"""
        for change in [
            {"class": "Unknown"},
            {"slots": {"author": ["writer"]}},
            {"slots": {"author": "novel"}},
            {"slots": {"author": "missing"}},
            {"slots": {"available": True}},
            {"slots": {"owner": "writer"}},
            {"id": "external"},
            {"label": None},
        ]:
            instances = deepcopy(self.instances)
            instances["novel"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                build_ontology(self.classes, instances)


class ProvenanceTests(unittest.TestCase):
    """本体核心对文件只关心证据、摘要与版本，无须启动存储或设备。"""

    def test_evidence_lifetime(self) -> None:
        """检索编号只在当前索引有效，结果去重后不能反向修改已登记的来源。"""
        sources = SourceIndex()
        hit = {"path": "catalog.json", "line": 3, "excerpt": "novel", "sha256": "a" * 64}
        first = sources.add_hits([hit])[0]
        second = sources.add_hits([hit])[0]
        self.assertEqual((first["ref"], second["ref"]), ("S1", "S2"))
        self.assertNotIn("sha256", first)
        hit["path"] = first["path"] = "other"
        evidence = sources.resolve("novel", ["S2", "S1"])
        self.assertEqual(evidence.locations, [{"path": "catalog.json", "line": 3, "sha256": "a" * 64}])
        evidence.locations.clear()
        self.assertEqual(sources.resolve("novel", ["S1"]).locations[0]["path"], "catalog.json")
        with self.assertRaises(ValueError):
            SourceIndex().resolve("novel", ["S1"])

    def test_version_isolation(self) -> None:
        """固定版本不受输入和读取结果影响，布尔值不能冒充版本零。"""
        versions = {"books": 0}
        catalog = VersionCatalog(versions, "head")
        versions["books"] = 1
        definition = {"instances": {"novel": {"sources": [{"path": "a", "sha256": "d"}]}}}
        read = Mock()
        self.assertEqual(catalog.review("books", definition, "head", read), [])
        read.assert_not_called()
        definition.clear()
        catalog.get_verified("books", 0)["instances"].clear()
        self.assertIn("novel", catalog.get_verified("books", 0)["instances"])
        for version in (1, False, "0"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                catalog.get_verified("books", version)

    def test_recheck_revokes_access(self) -> None:
        """来源消失或核对中断，旧的复核结果都要立即失效。"""
        catalog = VersionCatalog({"books": 1}, "second")
        definition = {
            "instances": {
                "novel": {
                    "sources": [
                        {"path": "a", "sha256": "d1"},
                        {"path": "b", "sha256": "d2"},
                    ]
                }
            }
        }
        read = Mock(return_value={"a": "d1", "b": "d2"})
        self.assertEqual(catalog.review("books", definition, "first", read), [])
        read.assert_called_once_with(["a", "b"])
        read.side_effect = OSError("读取中断")
        with self.assertRaises(OSError):
            catalog.review("books", definition, "first", read)
        with self.assertRaises(ValueError):
            catalog.get_verified("books", 1)
        read.side_effect = None
        read.return_value = {"a": "d1"}
        self.assertEqual(catalog.review("books", definition, "first", read), ["b"])
        with self.assertRaises(ValueError):
            catalog.get_verified("books", 1)
