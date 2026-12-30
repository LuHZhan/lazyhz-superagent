"""通过 CODING 官方下载接口取得材料，不使用浏览器 Cookie。

来源地址与临时签名只在信源内部使用，工作台仅提供本机材料地址。
"""

from __future__ import annotations

import http.client
import re
import unicodedata
from html import unescape
from html.parser import HTMLParser
from typing import TYPE_CHECKING, NotRequired, TypedDict
from urllib.parse import SplitResult, urlsplit

from sa.errors import BackendError
from sa.tasks.materials import raster_mime

if TYPE_CHECKING:
    from .source import CodingConfig

MAX_BYTES = 8 * 1024 * 1024
MAX_REFERENCES = 100
_RESOURCE = re.compile(r"/api/project/([0-9]+)/files/([0-9]+)/(?:imagePreview|download)")
_KM_IMAGE = re.compile(r"/api/km/v1/spaces/page/[0-9]+/blocks/[A-Za-z0-9_-]+/external/imagePreview")
_COS = re.compile(r"coding-net-production-file-[0-9]+\.cos\.[a-z0-9-]+\.myqcloud\.com")
_LINK = re.compile(r"""(!?)\[([^\]\n]*)\]\(\s*(?:<([^>\n]+)>|((?:[^\s()]|\([^()]*\))+))(?:\s+["'][^\n]*?["'])?\s*\)""")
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


class MaterialReference(TypedDict):
    """正文中的附件引用。信源在受理时补充缺陷编号和可选评论编号。"""

    name: str
    sourceUrl: str
    kind: str
    origin: str
    ordinal: int
    imageCount: int
    issueCode: NotRequired[str]
    commentId: NotRequired[str]
    error: NotRequired[str]


def _extract_links(raw: str) -> list[tuple[str, str, str]]:
    """解析一段正文，维持 Markdown 直链、引用式图片、HTML 图片的原有顺序。

    Args:
        raw: 单段缺陷描述或评论正文。

    Returns:
        候选附件的类别、显示名称和原始地址，交由调用方在该段内去重。
    """
    # 示例代码中的链接不应作为缺陷证据下载。
    text = re.sub(r"(?ms)^\s*(```|~~~).*?^\s*\1[^\n]*$", "", raw)
    text = re.sub(r"`[^`\n]*`", "", text)
    found: list[tuple[str, str, str]] = []
    for match in _LINK.finditer(text):
        kind = "image" if match[1] else "file"
        url = unescape(match[3] or match[4])
        if kind == "file" and not re.search(r"/files/|\.(?:pdf|txt|log|zip|json|csv)(?:[?#]|$)", url, re.IGNORECASE):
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
    return found


def discover_materials(description: str, comment: str = "") -> list[MaterialReference]:
    """在描述和评论内分别去重，记录每段原文的图片总数以供下载时核对。

    Args:
        description: 缺陷描述。
        comment: 可选的评论原文。

    Returns:
        按出现顺序排列的引用，超过数量上限时末项记录原因。
    """
    result: list[MaterialReference] = []
    for origin, raw in (("description", description), ("comment", comment)):
        found = _extract_links(raw)
        seen: set[str] = set()
        unique = []
        for kind, name, url in found:
            if url in seen:
                continue
            seen.add(url)
            unique.append(
                {"name": _name(name, kind), "sourceUrl": url, "kind": kind, "origin": origin, "ordinal": len(unique)}
            )
        image_count = sum(ref["kind"] == "image" for ref in unique)
        for reference in unique:
            reference["imageCount"] = image_count
            if len(result) == MAX_REFERENCES:
                result.append(
                    {
                        "name": "其余附件",
                        "sourceUrl": "",
                        "kind": "file",
                        "origin": origin,
                        "ordinal": len(unique),
                        "imageCount": image_count,
                        "error": "附件引用超过数量上限，未继续读取。",
                    }
                )
                return result
            result.append(reference)
    return result


def _url(value: object) -> SplitResult:
    """解析候选附件地址，拒绝内嵌凭据、片段和异常端口。

    Args:
        value: 原文引用或信源返回的下载地址。

    Returns:
        解析后的地址，调用方仍须核对允许的来源和主机。

    Raises:
        MaterialError: 地址不符合下载约束。
    """
    if not isinstance(value, str) or not value or len(value) > 16_000 or "\\" in value:
        raise MaterialError("附件地址无效，未下载。")
    if any(c.isspace() or ord(c) < 32 for c in value):
        raise MaterialError("附件地址无效，未下载。")
    try:
        parsed = urlsplit(value)
        if (
            parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or parsed.port not in (None, 443)
        ):
            raise ValueError
        return parsed
    except ValueError:
        raise MaterialError("附件地址无效，未下载。") from None


def _api(config: CodingConfig, action: str, **params: object) -> dict[str, object]:
    # Local import avoids a cycle when CodingSource imports discovery.
    from .source import CodingSource

    try:
        return CodingSource(config, None, None)._call(action, **params)
    except (RuntimeError, ValueError):
        raise MaterialError("CODING 无法提供附件下载信息，请核对令牌权限和附件是否仍可访问。") from None


def _urls(payload: dict[str, object], key: str) -> list[str]:
    values = payload.get(key)
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise MaterialError("CODING 附件下载信息格式无法确认，未下载。")
    return list(dict.fromkeys(values))


def _same_reference(left: str, right: str) -> bool:
    a, b = _url(left), _url(right)
    return (a.scheme, a.hostname, a.path) == (b.scheme, b.hostname, b.path)


def _download_url(config: CodingConfig, reference: MaterialReference) -> str:
    """按文件编号、COS 原始路径或单张知识库图片核对下载地址。

    Args:
        config: 受信任的 CODING 团队配置。
        reference: 来自缺陷描述或评论的持久化引用。

    Returns:
        待校验存储域名的下载地址。

    Raises:
        MaterialError: 来源不受支持或无法确认附件归属。
    """
    source = _url(reference.get("sourceUrl"))
    endpoint = _url(config.endpoint)
    same_team = (not source.scheme and not source.netloc and source.path.startswith("/")) or (
        source.scheme == "https" and source.hostname == endpoint.hostname
    )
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
    # API 只提供地址列表，不能按下标推断图片在 Markdown 或某条评论中的位置。
    if len(values) != 1 or reference.get("imageCount") != 1:
        raise MaterialError("CODING 未提供多张图片与原文的对应关系，无法安全匹配此图片。")
    if origin == "description":
        detail = _api(config, "DescribeIssue", IssueCode=int(code)).get("Issue")
        if not isinstance(detail, dict) or str(detail.get("Code")) != code:
            raise MaterialError("无法核对图片所属 BUG，未下载。")
        references = discover_materials(str(detail.get("Description") or ""))
        current = [ref for ref in references if ref["kind"] == "image"]
    else:
        current = _list_comment_images(config, code, str(reference.get("commentId", "")))
    if len(current) != 1 or current[0]["sourceUrl"] != reference["sourceUrl"]:
        raise MaterialError("图片原文已经变化或对应关系无法确认，未下载。")
    return values[0]


def _list_comment_images(config: CodingConfig, code: str, comment_id: str) -> list[MaterialReference]:
    """重新读取评论，确认所有图片都来自待核对的那条评论。

    Args:
        config: CODING 访问配置。
        code: 已校验的缺陷编号。
        comment_id: 原始附件引用记录的评论编号。

    Returns:
        当前评论中的图片引用。

    Raises:
        MaterialError: 评论编号或响应无效，或其他评论也有图片导致地址归属不明。
    """
    if not comment_id.isascii() or not comment_id.isdecimal():
        raise MaterialError("附件缺少可核对的评论编号，未下载。")
    comments = _api(config, "DescribeIssueCommentList", IssueCode=int(code)).get("CommentList")
    if not isinstance(comments, list) or any(not isinstance(row, dict) for row in comments):
        raise MaterialError("无法核对图片所属评论，未下载。")
    current = []
    for comment in comments:
        references = discover_materials("", str(comment.get("RawContent") or ""))
        images = [ref for ref in references if ref["kind"] == "image"]
        if images and str(comment.get("CommentId")) != comment_id:
            raise MaterialError("CODING 未提供评论图片与原评论的对应关系，无法安全匹配此图片。")
        current.extend(images)
    return current


def fetch_material(config: CodingConfig, reference: MaterialReference) -> tuple[str, bytes]:
    """核对工单、原文和下载地址后读取受支持的图片，禁止转发凭据到其他站点。

    Args:
        config: 当前项目的信源凭据和访问入口。
        reference: 受理时保存的附件来源。

    Returns:
        已检查的图片类型及内容。

    Raises:
        MaterialError: 附件归属无法核对、下载失败或内容不受支持。
    """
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
        mime = raster_mime(data)
        declared = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
        if mime is None or declared not in (mime, "application/octet-stream"):
            raise MaterialError("附件未返回受支持的图片内容，未保存。")
        return mime, data
    except (http.client.HTTPException, OSError, UnicodeError):
        raise MaterialError("附件下载连接中断，未保存；可在网络恢复后重试。") from None
    finally:
        connection.close()
