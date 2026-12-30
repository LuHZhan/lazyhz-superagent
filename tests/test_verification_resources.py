"""用临时配置验证工作台的安装选择、资源保存和引用。"""

import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from sa.execution.environments import EnvironmentCatalog
from sa.verification import resources


class ResourceTests(unittest.TestCase):
    """所有安装和配置都位于临时目录，不执行外部程序。"""

    def setUp(self):
        """准备带 TOML 注释的本机安装和 Docker 环境。"""
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "environments.toml"
        self.manager = self.root / "MuMuPlayer" / "nx_main" / "MuMuManager.exe"
        self.manager.parent.mkdir(parents=True)
        self.manager.touch()
        self.source = '# 项目环境\n[environments.default]\nimage = "example/worker"  # 已安装\n'
        self.path.write_text(self.source, encoding="utf8")
        self.windows = self.enterContext(
            patch.object(
                resources,
                "_windows_roots",
                return_value=[
                    self.root / "missing",
                    self.manager.parents[1],
                    self.manager.parents[1],
                ],
            )
        )
        data = resources.inventory(self.path)
        self.assertEqual(len(data["installations"]), 1)
        key = next(iter(data["installations"]))
        self.device = {
            "kind": "devices",
            "id": "mumu-0",
            "create": True,
            "revision": data["resourceRevision"],
            "fields": {"installation": key, "vm_index": 0, "adb_server_port": 5038, "enabled": True},
        }

    def test_save_device(self):
        """系统安装与已登记目录去重，换窗口时拒绝旧修订。"""
        resources.save(self.path, self.device)
        self.assertTrue(self.path.read_text(encoding="utf8").startswith(self.source))
        data = resources.inventory(self.path)
        self.assertEqual(len(data["installations"]), 1)
        self.assertNotIn(str(self.root), str(data))
        item = data["resources"]["devices"]["mumu-0"]
        self.assertEqual(item["installation"], self.device["fields"]["installation"])
        self.assertNotIn("root", item)
        preview = tomllib.loads(data["resourceToml"])
        self.assertEqual(preview["environments"]["default"], data["resources"]["environments"]["default"])
        self.assertEqual(preview["devices"]["mumu-0"], {k: v for k, v in item.items() if k != "installation"})
        self.assertNotIn(self.device["fields"]["installation"], data["resourceToml"])
        with self.assertRaisesRegex(ValueError, "已有更新"):
            resources.save(self.path, self.device)
        self.windows.return_value = []
        with self.path.open("a", encoding="utf8") as stream:
            stream.write('native_commit = "local" # 手工登记\n')
        self.device.update(revision=resources.inventory(self.path)["resourceRevision"], create=False)
        self.device["fields"].update(vm_index=2, enabled=False)
        resources.save(self.path, self.device)
        content = self.path.read_text(encoding="utf8")
        self.assertIn("# 手工登记", content)
        device = tomllib.loads(content)["devices"]["mumu-0"]
        self.assertEqual(device["native_commit"], "local")
        self.assertEqual(Path(device["root"]), self.manager.parents[1])
        self.assertFalse(device["enabled"])
        self.assertEqual(device["vm_index"], 2)

    def test_untrusted_installation(self):
        """表单不能传入自选目录、管理程序或失效选项。"""
        for extra in (
            {"root": str(self.root)},
            {"manager": str(self.manager)},
            {"installation": str(self.root)},
            {"vm_index": True},
            {"vm_index": -1},
            {"adb_server_port": 65536},
        ):
            with self.subTest(fields=extra), self.assertRaises(ValueError):
                resources.save(self.path, {**self.device, "fields": {**self.device["fields"], **extra}})
        self.manager.unlink()
        self.assertFalse(resources.inventory(self.path)["installations"])
        with self.assertRaisesRegex(ValueError, "已失效"):
            resources.save(self.path, self.device)
        self.assertEqual(self.path.read_text(encoding="utf8"), self.source)

    def test_missing_installation(self):
        """卸载后可停用旧引用，但不能继续启用，也不丢失手工配置。"""
        resources.save(self.path, self.device)
        self.manager.unlink()
        data = resources.inventory(self.path)
        self.assertIsNone(data["resources"]["devices"]["mumu-0"]["installation"])
        self.device.update(create=False, revision=data["resourceRevision"])
        with self.assertRaisesRegex(ValueError, "已失效"):
            resources.save(self.path, self.device)
        resources.save(self.path, {**self.device, "fields": {"enabled": False}})
        saved = tomllib.loads(self.path.read_text(encoding="utf8"))["devices"]["mumu-0"]
        self.assertFalse(saved["enabled"])
        self.assertEqual(Path(saved["root"]), self.manager.parents[1])

    def test_save_service(self):
        """只允许登记引用本机环境、禁止出站的回环 Metro。"""
        request = {**self.device, "kind": "services", "id": "metro.app"}
        fields = {"environment": "default", "container_port": 8081, "enabled": True}
        for extra in (
            {"environment": "missing"},
            {"container_port": 0},
            {"publish_host": "0.0.0.0"},
            {"allow_outbound": True},
        ):
            with self.subTest(fields=extra), self.assertRaises(ValueError):
                resources.save(self.path, {**request, "fields": {**fields, **extra}})
        resources.save(self.path, {**request, "fields": fields})
        item = resources.inventory(self.path)["resources"]["services"]["metro.app"]
        self.assertEqual(item["publish_host"], "127.0.0.1")
        self.assertEqual(item["driver"], "expo_metro")
        self.assertFalse(item["allow_outbound"])

    def test_copy_environment(self):
        """复制保留高级限制，只更新新 ID，不能改变开发进程已加载的配置。"""
        catalog = EnvironmentCatalog.load(self.path)
        original = catalog.get("default")
        self.path.write_text(self.source + 'timeout_seconds = 31\npids_limit = 48\nuser = "123:456"\n', encoding="utf8")
        request = {
            "kind": "environments",
            "copy_from": "default",
            "id": "unit.v2",
            "create": True,
            "revision": resources.inventory(self.path)["resourceRevision"],
            "fields": {"image": "example/test:2", "cpus": 1.5, "memory_mb": 1024, "enabled": True},
        }
        resources.save(self.path, request, catalog=catalog)
        self.assertIs(catalog.get("default"), original)
        self.assertTrue(self.path.read_text(encoding="utf8").startswith(self.source))
        profile = catalog.get("unit.v2")
        self.assertEqual((profile.timeout_seconds, profile.pids_limit, profile.user), (31, 48, "123:456"))
        self.assertEqual((profile.image, profile.cpus, profile.memory_mb), ("example/test:2", 1.5, 1024))
        self.assertEqual(profile, EnvironmentCatalog.load(self.path).get("unit.v2"))
        with self.assertRaisesRegex(ValueError, "已有更新"):
            resources.save(self.path, request, catalog=catalog)

    def test_environment_validation(self):
        """新建和修改沿用执行器约束，非法参数不落盘也不发布。"""
        catalog = EnvironmentCatalog.load(self.path)
        fields = {"image": "test/runner", "cpus": 1, "memory_mb": 512, "enabled": True}
        request = {
            "kind": "environments",
            "id": "runner",
            "create": True,
            "fields": fields,
            "revision": resources.inventory(self.path)["resourceRevision"],
        }
        for extra in (
            {"network": "host"},
            {"user": "0:0"},
            {"cpus": True},
            {"cpus": 65},
            {"memory_mb": 3},
            {"image": "--flag"},
            {"enabled": "false"},
            {"python": "sh"},
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                resources.save(self.path, {**request, "fields": fields | extra}, catalog=catalog)
        for extra in ({"id": "default"}, {"copy_from": "missing"}, {"id": "_bad"}, {"id": "a" * 65}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                resources.save(self.path, request | extra, catalog=catalog)
        self.assertEqual(self.path.read_text(encoding="utf8"), self.source)
        with self.assertRaisesRegex(ValueError, "未配置"):
            catalog.get("runner")
        resources.save(self.path, request, catalog=catalog)
        self.assertEqual(catalog.get("runner").network, "none")
