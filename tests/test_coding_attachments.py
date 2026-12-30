import io
import unittest
from unittest.mock import Mock, patch

from sa.sources.coding.attachments import (
    MAX_BYTES,
    MaterialError,
    discover_materials,
    fetch_material,
)
from sa.sources.coding.source import CodingConfig

KM = "/api/km/v1/spaces/page/123/blocks/example/external/imagePreview?scopeType=project&scopeId=12"
COS = "https://coding-net-production-file-1257242599.cos.ap-shanghai.myqcloud.com/one.png?sign=private"
PNG = b"\x89PNG\r\n\x1a\n" + b"fixture"


class Response(io.BytesIO):
    def __init__(self, data=PNG, *, status=200, mime="image/png", length=None):
        super().__init__(data)
        self.status = status
        self.headers = {"Content-Type": mime}
        if length is not None:
            self.headers["Content-Length"] = str(length)

    def getheader(self, name, default=None):
        return self.headers.get(name, default)


class DiscoveryTests(unittest.TestCase):
    def test_markdown_html_reference_images_and_file_metadata(self):
        text = f'![截图]({KM})\n<img src="{KM}" alt="重复" />\n![引用][img]\n[img]: /api/project/1/files/2/imagePreview\n[日志](https://example.net/test.log)'
        items = discover_materials(text, '<img src="/api/project/1/files/3/imagePreview?a=1&amp;b=2" alt="评论图片">')
        self.assertEqual(len(items), 4)
        self.assertEqual([item["kind"] for item in items], ["image", "file", "image", "image"])
        self.assertEqual(items[0]["imageCount"], 2)
        self.assertEqual(items[-1]["origin"], "comment")
        self.assertEqual(items[-1]["imageCount"], 1)
        self.assertIn("&b=2", items[-1]["sourceUrl"])

    def test_code_examples_and_regular_navigation_links_are_ignored(self):
        self.assertEqual(
            discover_materials("```md\n![x](/fake.png)\n```\n`![x](/fake.png)`\n[文档](https://example.com)"), []
        )

    def test_unsafe_image_reference_is_recorded_for_explicit_failure(self):
        (item,) = discover_materials("![图片](http://127.0.0.1/private)")
        self.assertEqual(item["sourceUrl"], "http://127.0.0.1/private")
        self.assertEqual(item["kind"], "image")

    def test_unclosed_markdown_link_is_bounded(self):
        self.assertEqual(discover_materials("![image](" + "a" * 12_000), [])

    def test_overflow_is_explicit_and_names_are_bounded(self):
        result = discover_materials("\n".join(f"![{i}](/api/project/1/files/{i}/imagePreview)" for i in range(110)))
        self.assertEqual(len(result), 101)
        self.assertIn("超过数量上限", result[-1]["error"])
        self.assertLessEqual(len(discover_materials(f"![{'a' * 400}]({KM})")[0]["name"]), 180)


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.config = CodingConfig(
            "https://example.coding.net/open-api", "demo", "7", frozenset({"7"}), frozenset({"3"}), "do-not-export"
        )
        self.reference = {**discover_materials(f"![截图]({KM})")[0], "issueCode": "4617"}
        self.response = Response()
        self.connection = Mock()
        self.connection.getresponse.side_effect = lambda: self.response
        self.transport = patch(
            "sa.sources.coding.attachments.http.client.HTTPSConnection", return_value=self.connection
        ).start()
        self.addCleanup(patch.stopall)
        self.api_calls = []

        def api(_config, action, **params):
            self.api_calls.append((action, params))
            if action == "DescribeIssueFileUrl":
                return {"DescriptionImageUrl": [COS], "CommentImageUrl": [COS], "AttachmentFileUrl": [], "Url": COS}
            if action == "DescribeIssue":
                return {"Issue": {"Code": 4617, "Description": f"![截图]({KM})"}}
            if action == "DescribeIssueCommentList":
                return {"CommentList": [{"CommentId": 8, "RawContent": f"![截图]({KM})"}]}
            self.fail(action)

        self.api_patcher = patch("sa.sources.coding.attachments._api", side_effect=api)
        self.api = self.api_patcher.start()

    def test_singleton_km_image_uses_official_api_then_downloads_without_token(self):
        self.assertEqual(fetch_material(self.config, self.reference), ("image/png", PNG))
        self.assertEqual(self.api_calls[0], ("DescribeIssueFileUrl", {"IssueCode": 4617, "QueryComment": False}))
        self.assertEqual(self.api_calls[1][0], "DescribeIssue")
        self.transport.assert_called_once_with(
            "coding-net-production-file-1257242599.cos.ap-shanghai.myqcloud.com", timeout=15
        )
        self.assertNotIn("Authorization", self.connection.request.call_args.kwargs["headers"])
        self.assertNotIn("Cookie", self.connection.request.call_args.kwargs["headers"])
        self.connection.close.assert_called_once()

    def test_file_id_path_uses_exact_file_lookup(self):
        reference = {**self.reference, "sourceUrl": "/api/project/12/files/15/imagePreview"}
        fetch_material(self.config, reference)
        self.assertEqual(self.api_calls, [("DescribeIssueFileUrl", {"IssueCode": 4617, "FileId": 15})])

    def test_direct_cos_reference_is_renewed_only_if_in_official_issue_results(self):
        fetch_material(self.config, {**self.reference, "sourceUrl": COS.replace("private", "expired")})
        self.assertIn("sign=private", self.connection.request.call_args.args[1])
        self.assertNotIn("expired", self.connection.request.call_args.args[1])

    def test_unrelated_cos_reference_is_not_downloaded(self):
        with self.assertRaisesRegex(MaterialError, "对应关系"):
            fetch_material(self.config, {**self.reference, "sourceUrl": COS.replace("one.png", "another.png")})
        self.transport.assert_not_called()

    def test_multi_image_arrays_are_not_matched_by_order(self):
        self.api.side_effect = None
        self.api.return_value = {"DescriptionImageUrl": [COS, COS.replace("one", "two")]}
        with self.assertRaisesRegex(MaterialError, "多张图片"):
            fetch_material(self.config, self.reference)
        self.transport.assert_not_called()

    def test_changed_description_is_not_silently_replaced(self):
        self.api.side_effect = [{"DescriptionImageUrl": [COS]}, {"Issue": {"Code": 4617, "Description": "changed"}}]
        with self.assertRaisesRegex(MaterialError, "原文已经变化"):
            fetch_material(self.config, self.reference)
        self.transport.assert_not_called()

    def test_comment_image_requires_matching_comment_id(self):
        reference = {**self.reference, "origin": "comment", "commentId": "8"}
        fetch_material(self.config, reference)
        self.assertEqual(self.api_calls[0][1]["QueryComment"], True)
        self.assertEqual(self.api_calls[1][0], "DescribeIssueCommentList")

    def test_image_from_other_comment_is_not_assigned_to_current_command(self):
        with self.assertRaisesRegex(MaterialError, "原评论"):
            fetch_material(self.config, {**self.reference, "origin": "comment", "commentId": "9"})
        self.transport.assert_not_called()

    def test_unsupported_file_is_metadata_only(self):
        with self.assertRaisesRegex(MaterialError, "其他附件尚未读取"):
            fetch_material(self.config, {**self.reference, "kind": "file"})
        self.api.assert_not_called()
        self.transport.assert_not_called()

    def test_unsafe_source_urls_never_send_credentials(self):
        for url in (
            "http://127.0.0.1/a",
            "file:///etc/passwd",
            "https://evil.net" + KM,
            "https://example.coding.net@evil.net" + KM,
            "//evil.net" + KM,
            "https://example.coding.net:8443" + KM,
            "/api/delete/project/12",
            "https://example.coding.net" + KM + "\r\nX: evil",
            "https://evil.net\\@example.coding.net" + KM,
        ):
            with self.subTest(url=url), self.assertRaises(MaterialError):
                fetch_material(self.config, {**self.reference, "sourceUrl": url})
        self.api.assert_not_called()
        self.transport.assert_not_called()

    def test_api_download_target_must_be_verified_https_cos_host(self):
        for url in (
            "https://127.0.0.1/private",
            "http://coding-net-production-file-1.cos.ap-shanghai.myqcloud.com/one.png",
            "https://coding-net-production-file-1.cos.ap-shanghai.myqcloud.com.evil.net/one.png",
            "https://user:secret@coding-net-production-file-1.cos.ap-shanghai.myqcloud.com/one.png",
        ):
            self.api.side_effect = [
                {"DescriptionImageUrl": [url]},
                {"Issue": {"Code": 4617, "Description": f"![截图]({KM})"}},
            ]
            with self.subTest(url=url), self.assertRaises(MaterialError):
                fetch_material(self.config, self.reference)
        self.transport.assert_not_called()

    def test_redirect_is_not_followed(self):
        self.response = Response(status=302)
        with self.assertRaisesRegex(MaterialError, "重定向"):
            fetch_material(self.config, self.reference)
        self.assertEqual(self.connection.request.call_count, 1)

    def test_http_permission_error_has_no_signed_url(self):
        self.response = Response(status=403)
        with self.assertRaises(MaterialError) as error:
            fetch_material(self.config, self.reference)
        self.assertIn("权限不足", str(error.exception))
        self.assertNotIn("private", str(error.exception))

    def test_json_or_html_error_page_cannot_be_saved_as_image(self):
        for data, mime in (
            (b'{"code":3015}', "application/json"),
            (b"<html>signin</html>", "image/png"),
            (PNG, "text/html"),
        ):
            self.response = Response(data, mime=mime)
            with self.subTest(mime=mime), self.assertRaisesRegex(MaterialError, "图片内容"):
                fetch_material(self.config, self.reference)

    def test_content_length_and_stream_size_are_bounded(self):
        for response in (
            Response(length=MAX_BYTES + 1),
            Response(b"x" * (MAX_BYTES + 1)),
            Response(PNG, length=100),
            Response(length="invalid"),
            Response(length="9" * 5000),
        ):
            self.response = response
            with self.assertRaises(MaterialError):
                fetch_material(self.config, self.reference)

    def test_connection_failure_sanitizes_arbitrary_provider_exception(self):
        self.connection.request.side_effect = OSError("secret URL sign=private")
        with self.assertRaises(MaterialError) as error:
            fetch_material(self.config, self.reference)
        self.assertNotIn("private", str(error.exception))
        self.connection.close.assert_called_once()

    def test_official_api_failure_is_safe(self):
        # Exercise the wrapper rather than its replacement used by other tests.
        self.api_patcher.stop()
        with patch("sa.sources.coding.source.CodingSource._call", side_effect=RuntimeError("token=secret")):
            with self.assertRaises(MaterialError) as error:
                fetch_material(self.config, self.reference)
        self.assertIn("核对令牌权限", str(error.exception))
        self.assertNotIn("secret", str(error.exception))
        self.transport.assert_not_called()


if __name__ == "__main__":
    unittest.main()
