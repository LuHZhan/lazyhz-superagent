"""在真实 stdio 封装与离线协议对端之间核对图片输入，不调用模型。"""

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sa.workers.codex import CodexWorkerRuntime
from sa.workers.materials import image_inputs
from tests.test_backends import PEER


class CodexMaterialsTests(unittest.TestCase):
    def test_protocol_sends_images_on_start_and_resume(self):
        image = b"\x89PNG\r\n\x1a\nfixture"
        peer = PEER.replace(
            "text = params['input'][0]['text']",
            """text = params['input'][0]['text']
        import base64
        assert len(params['input']) == 2
        assert params['input'][1]['type'] == 'image'
        assert params['input'][1]['url'].startswith('data:image/png;base64,')
        assert base64.b64decode(params['input'][1]['url'].split(',',1)[1]) == b'\\x89PNG\\r\\n\\x1a\\nfixture'
        assert json.loads(text)['attachments'][0]['status'] == 'ready'
        assert 'sourceUrl' not in text and 'inputImages' not in text
""",
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = CodexWorkerRuntime(sys.executable, root / "home", root / "work")
            self.addCleanup(runtime.close)
            task = {
                "id": "test",
                "issue": "4617",
                "title": "图片BUG",
                "description": "分析图片",
                "attachments": [{"id": "image", "status": "ready", "name": "image.png"}],
                "inputImages": [{"id": "image", "mimeType": "image/png", "data": image}],
            }
            with patch.object(runtime, "_argv", return_value=[sys.executable, "-u", "-c", peer, "normal"]):
                self.assertEqual(runtime.run_turn(task, "分析图片", None, lambda *args: None).kind, "question")
                answer = runtime.run_turn(task, "继续分析", "native-1", lambda *args: None)
                self.assertEqual(json.loads(answer.text)["instruction"], "继续分析")
        self.assertEqual(base64.b64decode(image_inputs(task)[0]["url"].split(",", 1)[1]), image)

    def test_no_images_means_text_only_compatibility(self):
        self.assertEqual(image_inputs({}), [])
