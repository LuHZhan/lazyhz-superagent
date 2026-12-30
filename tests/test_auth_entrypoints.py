import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sa.__main__ import account_action, launch_settings
from sa.app import Application, auth_mode, codex_settings, runtime_settings


class AuthenticationEntrypoints(unittest.TestCase):
    def test_default_is_siwc_and_explicit_cli_is_separate(self):
        with tempfile.TemporaryDirectory() as temporary, patch("sa.app.state_root", return_value=Path(temporary)):
            settings = {"SA_CODEX_BIN": sys.executable}
            self.assertEqual(auth_mode(settings), "siwc")
            self.assertEqual(codex_settings(settings)[1], Path(temporary) / "codex-home-siwc")
            self.assertEqual(
                codex_settings({**settings, "SA_CODEX_AUTH_MODE": "cli"})[1], Path(temporary) / "codex-home"
            )
            selected = {**settings, "SA_CODEX_HOME": str(Path(temporary) / "custom")}
            self.assertEqual(codex_settings(selected)[1], Path(temporary) / "custom" / "siwc")
            with self.assertRaisesRegex(ValueError, "独立目录"):
                codex_settings({**settings, "SA_CODEX_HOME": str(Path.home() / ".codex")})
            with self.assertRaisesRegex(ValueError, "不会自动切换"):
                auth_mode({"SA_CODEX_AUTH_MODE": "unknown"})

    def test_siwc_login_and_status_never_use_cli_or_print_tokens(self):
        auth = Mock()
        summary = {
            "authenticated": True,
            "planAuthorized": True,
            "email": "owner@example.test",
            "access_token": "secret-access",
            "refresh_token": "secret-refresh",
        }
        auth.login.return_value = auth.status.return_value = summary
        with patch("sa.__main__.siwc_auth", return_value=auth), patch("sa.__main__.subprocess.run") as run:
            for action in ("login", "status"):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(account_action(action, {}), 0)
                self.assertIn("owner@example.test", output.getvalue())
                self.assertNotIn("secret-", output.getvalue())
            run.assert_not_called()

    def test_cli_requires_explicit_mode_and_only_receives_dedicated_home(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch("sa.app.state_root", return_value=Path(temporary)),
            patch("sa.__main__.subprocess.run", return_value=SimpleNamespace(returncode=0)) as run,
        ):
            account_action("login", {"SA_CODEX_BIN": sys.executable, "SA_CODEX_AUTH_MODE": "cli"})
            self.assertEqual(run.call_args.args[0], [sys.executable, "login"])
            self.assertEqual(Path(run.call_args.kwargs["env"]["CODEX_HOME"]), Path(temporary) / "codex-home")
            self.assertNotIn("ACCESS_TOKEN", run.call_args.kwargs["env"])

    def test_status_prints_only_allowlisted_diagnostic(self):
        diagnostic = {"stage": "token_response", "reason": "token_type"}
        for value in (
            diagnostic,
            {**diagnostic, "body": "secret-body"},
            {"stage": "token_response", "reason": "secret-reason"},
            None,
        ):
            with self.subTest(diagnostic=value):
                auth = Mock()
                auth.status.return_value = {
                    "suspended": True,
                    "reason": "invalid_response",
                    "diagnostic": value,
                    "access_token": "secret-access",
                }
                output = io.StringIO()
                with patch("sa.__main__.siwc_auth", return_value=auth), contextlib.redirect_stdout(output):
                    account_action("status", {})
                result = json.loads(output.getvalue())
                self.assertNotIn("secret-", output.getvalue())
                self.assertEqual(result.get("diagnostic"), diagnostic if value == diagnostic else None)

    def test_logout_reports_actual_remote_revocation_confirmation(self):
        for confirmed in (True, False):
            with self.subTest(confirmed=confirmed):
                auth = Mock()
                auth.logout.return_value = {"authenticated": False, "remoteRevocationConfirmed": confirmed}
                output = io.StringIO()
                with patch("sa.__main__.siwc_auth", return_value=auth), contextlib.redirect_stdout(output):
                    account_action("logout", {})
                self.assertEqual("远端撤销未确认" in output.getvalue(), not confirmed)
                self.assertIn('"remoteRevocationConfirmed": ' + str(confirmed).lower(), output.getvalue())

    def test_explicit_rate_limit_resume_does_not_login_or_invoke_cli(self):
        auth = Mock()
        auth.resume_after_rate_limit.return_value = {"suspended": False, "authEpoch": 5}
        with (
            patch("sa.__main__.siwc_auth", return_value=auth),
            patch("sa.__main__.subprocess.run") as run,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(account_action("resume", {}, expected_epoch=4), 0)
            auth.resume_after_rate_limit.assert_called_once_with(4)
            auth.login.assert_not_called()
            auth.access.assert_not_called()
            run.assert_not_called()
            self.assertIn("未发起请求或重新投递任务", output.getvalue())
            with self.assertRaisesRegex(ValueError, "authEpoch"):
                account_action("resume", {})
            with self.assertRaisesRegex(ValueError, "SIWC"):
                account_action("resume", {"SA_CODEX_AUTH_MODE": "cli"}, expected_epoch=4)

    def test_env_can_configure_mode_but_does_not_import_oauth_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".env.local").write_text(
                "SA_CODEX_AUTH_MODE=siwc\nSA_CODEX_MODEL=selected-model\n"
                "SA_CODEX_REASONING_EFFORT=high\nACCESS_TOKEN=never-import-this\n",
                encoding="utf-8",
            )
            values = runtime_settings({}, root)
            self.assertEqual(values["SA_CODEX_MODEL"], "selected-model")
            self.assertEqual(values["SA_CODEX_REASONING_EFFORT"], "high")
            overridden = runtime_settings({"SA_CODEX_REASONING_EFFORT": "medium"}, root)
            self.assertEqual(overridden["SA_CODEX_REASONING_EFFORT"], "medium")
            self.assertNotIn("ACCESS_TOKEN", values)
            self.assertEqual(runtime_settings({"SA_CODEX_AUTH_MODE": "cli"}, root)["SA_CODEX_AUTH_MODE"], "cli")

    def test_project_launch_preserves_paths_and_keeps_other_modes_separate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / ".env.local").write_text(
                "SA_MODE=live\nSA_PORT=4315\nSA_DATA_DIR=existing/data\n"
                "SA_CODEX_HOME=existing/home\nSA_WORKSPACE_EXECUTION=docker\nSA_WORKERS=3\n"
                "DEEPSEEK_API_KEY=test-only\nSA_TRACE_ENABLED=1\nSA_CODEX_ROLLOUT_TRACE=1\n"
                "CODING_AUTHOR_ID=101\n",
                encoding="utf-8",
            )
            args = SimpleNamespace(project_dir=root, mode=None, port=None, data_dir=None)
            self.assertEqual(launch_settings(args, {}), ("live", 4315, root / "existing/data"))
            settings = runtime_settings({}, root)
            self.assertNotIn("SA_WORKERS", settings)
            self.assertEqual(settings["SA_WORKSPACE_EXECUTION"], "docker")
            self.assertEqual(settings["DEEPSEEK_API_KEY"], "test-only")
            self.assertEqual(settings["SA_CODEX_HOME"], str(root / "existing/home"))
            self.assertNotIn("CODING_AUTHOR_ID", settings)  # Reloaded by each poll.
            args.mode = "demo"
            with patch("sa.__main__.state_root", return_value=root / "state"):
                self.assertEqual(launch_settings(args, {}), ("demo", 4310, root / "state/demo"))
            args.port = 0
            args.data_dir = root / "explicit"
            self.assertEqual(
                launch_settings(args, {"SA_PORT": "4321", "SA_MODE": "live"}), ("demo", 0, root / "explicit")
            )

    def test_snapshot_exposes_only_safe_account_fields(self):
        with tempfile.TemporaryDirectory() as temporary:
            app = Application("demo", Path(temporary), {}, project_root=Path(temporary))
            try:
                app.auth_mode = "siwc"
                app.auth = Mock()
                app.auth.status.return_value = {
                    "authenticated": True,
                    "planAuthorized": True,
                    "email": "owner@example.test",
                    "access_token": "private-token",
                    "internal": {"refresh_token": "secret"},
                }
                snapshot = app.snapshot()
                self.assertEqual(snapshot["authentication"]["email"], "owner@example.test")
                self.assertNotIn("token", json.dumps(snapshot["authentication"]))
                runtime = Mock(auth_restart_required=True)
                app.workers.factory = lambda identity, tools: runtime
                app.workers.get(
                    {"id": "task", "workerId": "worker", "assignmentId": "assignment", "workerTypeId": "demo"}
                )
                self.assertTrue(app.snapshot()["authentication"]["restartRequired"])
                app.auth.status.side_effect = RuntimeError("private error body")
                failed = app.snapshot()["authentication"]
                self.assertTrue(failed["suspended"])
                self.assertNotIn("private", json.dumps(failed))
            finally:
                app.close()


if __name__ == "__main__":
    unittest.main()
