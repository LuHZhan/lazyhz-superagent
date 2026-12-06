"""Resolve CODING materials through its official download API, never browser cookies.

Source URLs are private references. Callers must expose a local material URL rather
than these references or the short-lived COS signatures returned by CODING.
"""

from __future__ import annotations

import http.client
import re
import unicodedata
from html import unescape
from html.parser import HTMLParser
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from sa.errors import BackendError

if TYPE_CHECKING:
    from .source import CodingConfig

MAX_BYTES = 8 * 1024 * 1024
MAX_REFERENCES = 100
_RESOURCE = re.compile(r"/api/project/([0-9]+)/files/([0-9]+)/(?:imagePreview|download)")
_KM_IMAGE = re.compile(r"/api/km/v1/spaces/page/[0-9]+/blocks/[A-Za-z0-9_-]+/external/imagePreview")
_COS = re.compile(r"coding-net-production-file-[0-9]+\.cos\.[a-z0-9-]+\.myqcloud\.com")
_LINK = re.compile(r'''(!?)\[([^\]\n]*)\]\(\s*(?:<([^>\n]+)>|((?:[^\s()]|\([^()]*\))+))(?:\s+["'][^\n]*?["'])?\s*\)''')
_REFERENCE = re.compile(r"!\[([^\]\n]*)\]\[([^\]\n]*)\]")
_DEFINITION = re.compile(r"(?m)^\s{0,3}\[([^\]\n]+)\]:\s*<?([^\s>]+)>?")


class MaterialError(BackendError):
    """A safe, locally defined failure suitable for task material status."""


def _name(value: str, kind: str) -> str:
    # Display names are labels only; they never become filesystem paths.
    clean = "".join(c for c in unescape(value) if not unicodedata.category(c).startswith("C"))
    return clean.strip()[:180] or ("CODING 图片" if kind == "image" else "CODING 附件")


class _Images(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.images: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "img" or len(self.images) > MAX_REFERENCES:
            return
        attributes = dict(attrs)
        if attributes.get("src"):
            self.images.append((attributes.get("alt") or "", attributes["src"]))


def discover_materials(description: str, comment: str = "") -> list[dict]:
    """Parse references without I/O. The source later adds issueCode/commentId.

    imageCount describes the unique image references in that one body. It is
    checked against fresh API data before mapping a singleton KM image. Ordinary
    file links remain visible metadata; this version downloads raster images only.
    """
    result: list[dict] = []
    for origin, raw in (("description", description), ("comment", comment)):
        # Literal examples are not attached evidence.
        text = re.sub(r"(?ms)^\s*(```|~~~).*?^\s*\1[^\n]*$", "", raw)
        text = re.sub(r"`[^`\n]*`", "", text)
        found: list[tuple[str, str, str]] = []
        for match in _LINK.finditer(text):
            kind = "image" if match[1] else "file"
            url = unescape(match[3] or match[4])
            if kind == "file" and not re.search(r"/files/|\.(?:pdf|txt|log|zip|json|csv)(?:[?#]|$)", url, re.I):
                continue
            found.append((kind, match[2], url))
            if len(found) > MAX_REFERENCES:
                break
        definitions = {m[1].strip().casefold(): m[2] for m in _DEFINITION.finditer(text)}
        for match in _REFERENCE.finditer(text):
            url = definitions.get((match[2] or match[1]).strip().casefold())
            if url:
                found.append(("image", match[1], unescape(url)))
            if len(found) > MAX_REFERENCES:
                break
        html = _Images()
        html.feed(text)
        found.extend(("image", name, url) for name, url in html.images)
        seen: set[str] = set()
        unique = []
        for kind, name, url in found:
            if url in seen:
                continue
            seen.add(url)
            unique.append({"name": _name(name, kind), "sourceUrl": url,
                           "kind": kind, "origin": origin, "ordinal": len(unique)})
        image_count = sum(ref["kind"] == "image" for ref in unique)
        for reference in unique:
            reference["imageCount"] = image_count
            if len(result) == MAX_REFERENCES:
                result.append({"name": "其余附件", "sourceUrl": "", "kind": "file",
                               "origin": origin, "ordinal": len(unique), "imageCount": image_count,
                               "error": "附件引用超过数量上限，未继续读取。"})
                return result
            result.append(reference)
    return result


def _url(value: object):
    if not isinstance(value, str) or not value or len(value) > 16_000 or "\\" in value:
        raise MaterialError("附件地址无效，未下载。")
    if any(c.isspace() or ord(c) < 32 for c in value):
        raise MaterialError("附件地址无效，未下载。")
    try:
        parsed = urlsplit(value)
        if parsed.username is not None or parsed.password is not None or parsed.fragment or parsed.port not in (None, 443):
            raise ValueError
        return parsed
    except ValueError:
        raise MaterialError("附件地址无效，未下载。") from None


def _api(config: CodingConfig, action: str, **params: object) -> dict:
    # Local import avoids a cycle when CodingSource imports discovery.
    from .source import CodingSource

    try:
        return CodingSource(config, None, None)._call(action, **params)
    except (RuntimeError, ValueError):
        raise MaterialError("CODING 无法提供附件下载信息，请核对令牌权限和附件是否仍可访问。") from None


def _urls(payload: dict, key: str) -> list[str]:
    values = payload.get(key)
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise MaterialError("CODING 附件下载信息格式无法确认，未下载。")
    return list(dict.fromkeys(values))


def _same_reference(left: str, right: str) -> bool:
    a, b = _url(left), _url(right)
    return (a.scheme, a.hostname, a.path) == (b.scheme, b.hostname, b.path)


def _download_url(config: CodingConfig, reference: dict) -> str:
    source = _url(reference.get("sourceUrl"))
    endpoint = _url(config.endpoint)
    same_team = ((not source.scheme and not source.netloc and source.path.startswith("/"))
                 or (source.scheme == "https" and source.hostname == endpoint.hostname))
    direct_cos = source.scheme == "https" and _COS.fullmatch(source.hostname or "")
    resource = _RESOURCE.fullmatch(source.path) if same_team else None
    km_image = _KM_IMAGE.fullmatch(source.path) if same_team else None
    if not (resource or km_image or direct_cos):
        raise MaterialError("附件不属于允许读取的 CODING 图片资源，未下载。")
    code = str(reference.get("issueCode", ""))
    if not code.isascii() or not code.isdecimal():
        raise MaterialError("附件缺少可核对的 BUG 编号，未下载。")
    origin = reference.get("origin")
    if origin not in ("description", "comment"):
        raise MaterialError("附件缺少可核对的正文来源，未下载。")
    if resource:
        data = _api(config, "DescribeIssueFileUrl", IssueCode=int(code), FileId=int(resource[2]))
        result = data.get("Url")
        if isinstance(result, str) and result:
            return result
        raise MaterialError("CODING 未返回此附件的下载地址，未下载。")
    data = _api(config, "DescribeIssueFileUrl", IssueCode=int(code), QueryComment=origin == "comment")
    values = _urls(data, "DescriptionImageUrl" if origin == "description" else "CommentImageUrl")
    if direct_cos:
        matches = [value for value in values if _same_reference(reference["sourceUrl"], value)]
        if len(matches) == 1:
            return matches[0]
        raise MaterialError("无法核对附件与 BUG 的对应关系，未下载。")
    # The API provides arrays, not original-reference mappings. Never assume
    # their order corresponds to Markdown or to an individual comment.
    if len(values) != 1 or reference.get("imageCount") != 1:
        raise MaterialError("CODING 未提供多张图片与原文的对应关系，无法安全匹配此图片。")
    if origin == "description":
        detail = _api(config, "DescribeIssue", IssueCode=int(code)).get("Issue")
        if not isinstance(detail, dict) or str(detail.get("Code")) != code:
            raise MaterialError("无法核对图片所属 BUG，未下载。")
        current = [ref for ref in discover_materials(str(detail.get("Description") or "")) if ref["kind"] == "image"]
    else:
        comment_id = str(reference.get("commentId", ""))
        if not comment_id.isascii() or not comment_id.isdecimal():
            raise MaterialError("附件缺少可核对的评论编号，未下载。")
        comments = _api(config, "DescribeIssueCommentList", IssueCode=int(code)).get("CommentList")
        if not isinstance(comments, list) or any(not isinstance(row, dict) for row in comments):
            raise MaterialError("无法核对图片所属评论，未下载。")
        current = []
        for comment in comments:
            images = [ref for ref in discover_materials("", str(comment.get("RawContent") or "")) if ref["kind"] == "image"]
            if images and str(comment.get("CommentId")) != comment_id:
                raise MaterialError("CODING 未提供评论图片与原评论的对应关系，无法安全匹配此图片。")
            current.extend(images)
    if len(current) != 1 or current[0]["sourceUrl"] != reference["sourceUrl"]:
        raise MaterialError("图片原文已经变化或对应关系无法确认，未下载。")
    return values[0]


def _raster_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def fetch_material(config: CodingConfig, reference: dict) -> tuple[str, bytes]:
    """Return verified raster bytes; credentials/signatures never leave this call."""
    if reference.get("kind") != "image":
        raise MaterialError("当前仅自动读取 PNG、JPEG、GIF 和 WebP 图片，其他附件尚未读取。")
    target = _url(_download_url(config, reference))
    if target.scheme != "https" or not _COS.fullmatch(target.hostname or ""):
        raise MaterialError("CODING 返回的下载地址不在已核验的 HTTPS 存储范围，未下载。")
    # The source token goes only to the CODING Open API. COS uses its temporary
    # signed URL, without Authorization, cookies, referer or automatic redirects.
    connection = http.client.HTTPSConnection(target.hostname, timeout=15)
    try:
        path = target.path + ("?" + target.query if target.query else "")
        connection.request("GET", path, headers={"Accept": "image/png,image/jpeg,image/gif,image/webp"})
        response = connection.getresponse()
        if 300 <= response.status < 400:
            raise MaterialError("附件下载发生重定向，未向其他地址转发请求。")
        if response.status in (401, 403):
            raise MaterialError("附件下载权限不足或下载地址已过期，请重新核对材料。")
        if response.status != 200:
            raise MaterialError(f"附件下载失败（HTTP {response.status}）。")
        length = response.getheader("Content-Length")
        if length is not None and (not re.fullmatch(r"[0-9]{1,20}", length) or int(length) > MAX_BYTES):
            raise MaterialError("附件大小无法确认或超过 8 MiB，未读取。")
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise MaterialError("附件超过 8 MiB，未保存。")
        if length is not None and len(data) != int(length):
            raise MaterialError("附件未完整下载，未保存。")
        mime = _raster_mime(data)
        declared = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
        if mime is None or declared not in (mime, "application/octet-stream"):
            raise MaterialError("附件未返回受支持的图片内容，未保存。")
        return mime, data
    except (http.client.HTTPException, OSError, UnicodeError):
        raise MaterialError("附件下载连接中断，未保存；可在网络恢复后重试。") from None
    finally:
        connection.close()
