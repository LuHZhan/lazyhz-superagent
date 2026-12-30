import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sa.sources.coding.token import load_coding_token, project_token_path, prompt_project_token, save_project_token


class ProjectTokenTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_environment_and_missing_file(self):
        self.assertEqual(load_coding_token({}, self.root), "")
        path = project_token_path(self.root)
        path.parent.mkdir()
        path.write_bytes(b"not valid")
        self.assertEqual(load_coding_token({"CODING_TOKEN": " temporary "}, self.root), "temporary")

    def test_local_env_file_precedence(self):
        path = self.root / ".env.local"
        path.write_bytes(b"\xef\xbb\xbf# local\r\nOTHER=unused\r\nCODING_TOKEN='fixture#value' # note\r\n")
        self.assertEqual(load_coding_token({"CODING_TOKEN": "explicit"}, self.root), "explicit")
        self.assertEqual(load_coding_token({"CODING_TOKEN": ""}, self.root), "fixture#value")
        path.write_text("CODING_TOKEN=fixture-token\n", encoding="utf-8")
        self.assertEqual(load_coding_token({}, self.root), "fixture-token")
        path.write_text("CODING_TOKEN=\n", encoding="utf-8")
        self.assertEqual(load_coding_token({}, self.root), "")

    def test_invalid_env_file_reports_line_without_value(self):
        (self.root / ".env.local").write_text('OTHER=test\nCODING_TOKEN="private-test\n', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "第 2 行") as error:
            load_coding_token({}, self.root)
        self.assertNotIn("private-test", str(error.exception))

    @unittest.skipUnless(os.name == "nt", "needs Windows DPAPI")
    def test_encrypted_file_round_trip_in_new_process_and_rotation(self):
        first = "synthetic-test-token-one"
        path = save_project_token(self.root, first)
        self.assertEqual(path, self.root / ".sa" / "coding-token.dpapi")
        self.assertNotIn(first.encode(), path.read_bytes())
        # Independent interpreter; the result is a boolean, not the decrypted token.
        script = (
            "from sa.sources.coding.token import load_coding_token; from pathlib import Path; "
            "import sys; sys.exit(load_coding_token({}, Path(sys.argv[1])) != 'synthetic-test-token-one')"
        )
        subprocess.run([sys.executable, "-c", script, str(self.root)], check=True)
        save_project_token(self.root, "replacement-test-token")
        (self.root / ".env.local").write_text("CODING_TOKEN=\n", encoding="utf-8")
        self.assertEqual(load_coding_token({"CODING_TOKEN": " "}, self.root), "replacement-test-token")
        (self.root / ".env.local").write_text("CODING_TOKEN=file-override\n", encoding="utf-8")
        self.assertEqual(load_coding_token({}, self.root), "file-override")

    @unittest.skipUnless(os.name == "nt", "needs Windows DPAPI")
    def test_invalid_input_failed_replacement_and_corrupt_file(self):
        original = "synthetic-test-token"
        bad_input = "synthetic-new\nline"
        path = save_project_token(self.root, original)
        with self.assertRaises(ValueError):
            save_project_token(self.root, bad_input)
        with patch("sa.sources.coding.token.os.replace", side_effect=PermissionError("busy")):
            with self.assertRaises(PermissionError):
                save_project_token(self.root, "new-test-token")
        self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertEqual(load_coding_token({}, self.root), original)
        path.write_bytes(b"corrupted")
        with self.assertRaisesRegex(ValueError, "重新保存"):
            load_coding_token({}, self.root)

    @unittest.skipUnless(os.name == "nt", "needs Windows DPAPI")
    def test_interactive_prompt_masks_input_and_preserves_previous_on_cancel(self):
        with (
            patch("sa.sources.coding.token.sys.stdin.isatty", return_value=True),
            patch("sa.sources.coding.token.getpass.getpass", return_value="synthetic-input"),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(prompt_project_token(self.root), "synthetic-input")
        self.assertIn(str(project_token_path(self.root)), out.getvalue())
        self.assertNotIn("synthetic-input", out.getvalue())
        with (
            patch("sa.sources.coding.token.sys.stdin.isatty", return_value=True),
            patch("sa.sources.coding.token.getpass.getpass", side_effect=EOFError),
        ):
            with self.assertRaisesRegex(ValueError, "取消"):
                prompt_project_token(self.root)
        self.assertEqual(load_coding_token({}, self.root), "synthetic-input")

    def test_noninteractive_input_preserves_files(self):
        with (
            patch("sa.sources.coding.token.sys.stdin.isatty", return_value=False),
            patch("sa.sources.coding.token.getpass.getpass") as read,
        ):
            with self.assertRaises(ValueError):
                prompt_project_token(self.root)
        read.assert_not_called()
        self.assertFalse(project_token_path(self.root).exists())
