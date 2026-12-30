"""Worker 类型目录的配置校验、可用性和信息边界。"""

import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sa.errors import BackendError
from sa.workers.catalog import WorkerType, WorkerTypeCatalog


class WorkerTypeCatalogTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "workers.toml"
        self.command = self.path.parent / "private tools" / "agent.exe"
        self.config = f'[types.claude]\nname = "Claude Code"\nruntime = "acp"\ncommand = \'{self.command}\'\n'

    def test_effort_is_part_of_codex_binding(self) -> None:
        """调整推理强度需要新绑定，未设置时保留历史配置指纹。"""
        import hashlib
        import json

        default = WorkerType("codex", "Codex", "codex", model="test")
        legacy = ("codex", "codex", "None", (), (), "None", "", "test")
        self.assertEqual(default.config_id, hashlib.sha256(json.dumps(legacy).encode()).hexdigest())
        high = WorkerType("codex", "Codex", "codex", model="test", reasoning_effort="high")
        self.assertNotEqual(default.config_id, high.config_id)

    def test_real_and_demo_defaults_are_isolated(self) -> None:
        real = WorkerTypeCatalog.load(self.path)
        demo = WorkerTypeCatalog.demo()
        self.assertEqual(real, WorkerTypeCatalog.codex())
        for catalog, type_id, name, other in (
            (real, "codex", "Codex", "demo"),
            (demo, "demo", "Demo", "codex"),
        ):
            with self.subTest(type_id=type_id):
                self.assertEqual(catalog.default_id, type_id)
                self.assertEqual(catalog.options(), [{"id": type_id, "name": name, "available": True}])
                self.assertEqual(catalog.get(type_id).runtime, type_id)
                self.assertEqual(catalog.ensure_available(type_id), type_id)
                self.assertEqual(catalog.ensure_available(None), type_id)
                for invalid in ("", " ", "unknown", other):
                    with self.assertRaisesRegex(ValueError, "未知"):
                        catalog.ensure_available(invalid)

    def test_codex_status_only_affects_the_requested_snapshot(self) -> None:
        self.path.write_text(self.config, encoding="utf-8")
        catalog = WorkerTypeCatalog.load(self.path)
        paused = catalog.with_codex_status("Codex 已暂停")
        self.assertEqual(
            paused.options()[0],
            {
                "id": "codex",
                "name": "Codex",
                "available": False,
                "reason": "Codex 已暂停",
            },
        )
        self.assertEqual(paused.options()[1:], catalog.options()[1:])
        resumed = paused.with_codex_status(None)
        self.assertEqual(resumed.options(), catalog.options())
        for available in (catalog, resumed):
            available.ensure_available("codex")
            self.assertNotIn("reason", available.options()[0])
        with self.assertRaisesRegex(ValueError, "Codex 已暂停"):
            paused.ensure_available("codex")
        demo = WorkerTypeCatalog.demo()
        self.assertIs(demo.with_codex_status("Codex 已暂停"), demo)
        demo.ensure_available("demo")

    def test_acp_registration_is_read_only_and_does_not_start_processes(self) -> None:
        self.path.write_text(
            self.config
            + 'args = ["acp", "private-argument"]\n'
            + self.config.replace("claude", "disabled")
            + "enabled = false\n",
            encoding="utf-8-sig",
        )
        with patch("subprocess.Popen") as popen:
            catalog = WorkerTypeCatalog.load(self.path)
            self.assertEqual(catalog.default_id, "codex")
            claude = catalog.get("claude")
            self.assertEqual(claude.command, self.command)
            self.assertEqual(claude.args, ("acp", "private-argument"))
            self.assertTrue(claude.enabled)
            self.assertEqual(catalog.get("disabled").args, ())
            self.assertFalse(catalog.get("disabled").enabled)
            self.assertRaises(FrozenInstanceError, setattr, claude, "enabled", False)
            self.assertRaises(FrozenInstanceError, setattr, catalog, "_types", ())
            options = catalog.options()
            self.assertEqual([option["id"] for option in options], ["codex", "claude", "disabled"])
            for option, reason in zip(options[1:], ("ACP", "禁用"), strict=True):
                self.assertEqual(set(option), {"id", "name", "available", "reason"})
                self.assertFalse(option["available"])
                self.assertIn(reason, option["reason"])
                with self.assertRaises(ValueError) as error:
                    catalog.ensure_available(option["id"])
                self.assertEqual(str(error.exception), option["reason"])
            for view in (repr(claude), repr(catalog), repr(options)):
                self.assertNotIn("private", view)
            options[0]["available"] = False
            self.assertTrue(catalog.options()[0]["available"])
            popen.assert_not_called()

    def test_binding_depends_on_execution_settings_and_not_display_name_or_secret(self) -> None:
        self.path.write_text(
            self.config + 'isolation_verified=true\nenv=["ANTHROPIC_API_KEY"]\naccount_ref="first"\n', encoding="utf-8"
        )
        catalog = WorkerTypeCatalog.load(self.path)
        codex = catalog.get("codex")
        (agent,) = catalog.acp_types
        with self.assertRaisesRegex(BackendError, "尚未验证"):
            catalog.get_bound(agent.id, agent.config_id)
        active = catalog.configured(codex, {agent.id: None})
        self.assertIs(active.get_bound(agent.id, agent.config_id), agent)
        self.assertIs(active.get_bound("codex", None), codex)
        with self.assertRaisesRegex(BackendError, "变更"):
            active.get_bound(agent.id, None)
        with patch.dict("os.environ", ANTHROPIC_API_KEY="rotated-secret"):
            self.assertEqual(agent.config_id, replace(agent, name="Renamed", enabled=False).config_id)
            self.assertNotIn("ANTHROPIC", str(active.state()))
        for change in (
            {"args": ("server",)},
            {"home": self.path.parent},
            {"account_ref": "next"},
            {"env": ("OTHER_API_KEY",)},
            {"command": self.path},
            {"model": "another"},
        ):
            with self.subTest(change=change), self.assertRaisesRegex(BackendError, "变更"):
                active.get_bound(agent.id, replace(agent, **change).config_id)

    def test_rejects_overlapping_profiles_and_reserved_credentials(self) -> None:
        profile = self.path.parent / "profiles"
        for path in (profile, profile / ".config", profile.parent):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "重叠"):
                self.path.write_text(
                    self.config + f"home='{profile}'\n" + self.config.replace("claude", "other") + f"home='{path}'\n",
                    encoding="utf-8",
                )
                WorkerTypeCatalog.load(self.path)
        for name in (
            "SA_API_KEY",
            "OPENAI_API_KEY",
            "DEEPSEEK_API_KEY",
            "CODING_ACCESS_TOKEN",
            "CODEX_AUTH_TOKEN",
            "PATH",
            "NODE_OPTIONS",
            "PYTHONPATH",
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "env"):
                self.path.write_text(self.config + f'env=["{name}"]\naccount_ref="test"', encoding="utf-8")
                WorkerTypeCatalog.load(self.path)

    def test_invalid_catalog_is_rejected_in_full(self) -> None:
        for config in (
            "",
            "[types]",
            "[types.claude]",
            "types = []",
            "types.claude = true",
            'default = "claude"\n' + self.config,
            self.config + self.config,
            self.config + "[types.invalid]\n",
            self.config + "available = true\n",
            self.config + 'id = "other"\n',
            self.config + "env = {}\n",
            self.config + "enabled = 1\n",
            self.config + "isolation_verified = 1\n",
            self.config + 'env = ["ANTHROPIC_API_KEY"]\n',
            self.config + 'home = "relative"\n',
            self.config + f"home = '{Path.home() / '.codex' / 'test'}'\n",
            self.config + 'args = "acp"\n',
            self.config + 'args = ["acp", 42]\n',
            self.config + 'args = [" "]\n',
            self.config.replace('"Claude Code"', '""'),
            self.config.replace('"Claude Code"', "42"),
            self.config.replace('"acp"', '"codex"'),
            self.config.replace('"acp"', '"demo"'),
            self.config.replace('"acp"', '"unknown"'),
            self.config.replace(str(self.command), "agent.exe"),
            self.config.replace(str(self.command), ""),
            self.config.split("command")[0],
        ):
            with self.subTest(config=config), self.assertRaises(ValueError):
                self.path.write_text(config, encoding="utf-8")
                WorkerTypeCatalog.load(self.path)

    def test_reserved_or_invalid_ids_are_rejected(self) -> None:
        for type_id in ("codex", "demo", "Codex", "", "a b", "../a", "-id", "a" * 65):
            with self.subTest(type_id=type_id), self.assertRaises(ValueError):
                self.path.write_text(self.config.replace("claude", f'"{type_id}"'), encoding="utf-8")
                WorkerTypeCatalog.load(self.path)

    def test_invalid_config_does_not_disclose_arguments(self) -> None:
        for args in ('["secret", 23]', '["secret"'):
            self.path.write_text(self.config + f"args = {args}\n", encoding="utf-8")
            with self.subTest(args=args), self.assertRaises(ValueError) as error:
                WorkerTypeCatalog.load(self.path)
            self.assertNotIn("secret", str(error.exception))
            self.assertNotIn("private", str(error.exception))
