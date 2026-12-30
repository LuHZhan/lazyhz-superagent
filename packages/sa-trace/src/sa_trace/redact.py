"""有界脱敏：只接收普通 JSON 值，不调用任意对象的 repr/序列化方法。"""

import math
import re
from dataclasses import dataclass
from typing import Any

REDACTED = "[REDACTED]"
TRUNCATED = "[TRUNCATED]"
_SENSITIVE = {
    "authorization",
    "proxyauthorization",
    "cookie",
    "setcookie",
    "password",
    "passwd",
    "secret",
    "clientsecret",
    "credential",
    "credentials",
    "token",
    "accesstoken",
    "refreshtoken",
    "idtoken",
    "apikey",
    "codingtoken",
    "deepseekapikey",
    "openaiapikey",
    "account",
    "accountid",
    "accountdata",
    "email",
    "privatekey",
    "auth",
    "authdata",
    "codeverifier",
    "oauthcode",
    "authcode",
    "authurl",
    "loginurl",
    "callbackurl",
    "environment",
    "env",
    "environ",
    "encryptedcontent",
    "jwt",
}
_LABELED_SECRET = re.compile(
    r"(?i)(\b(?:authorization|proxy-authorization|cookie|set-cookie|password|passwd|"
    r"(?:[A-Z][A-Z0-9]*[_-])*(?:api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"id[_-]?token|client[_-]?secret|token|secret)|code_verifier)\b"
    r"\s*[\"']?\s*[:=]\s*)(?:[\"'][^\"'\r\n]*[\"']|[^\s,;}&]+)"
)
_BEARER = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+")
_KEY = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9_]{12,})\b")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
_URL_SECRET = re.compile(r"(?i)([?&](?:code|state|token|access_token|refresh_token|api_key|key)=)[^&#\s]+")
_PRIVATE_KEY = re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-]*PRIVATE KEY-----|$)")


@dataclass
class Sanitized:
    value: Any
    redacted: bool = False
    truncated: bool = False


def sanitize(
    value: Any, *, max_chars: int = 32_768, max_nodes: int = 512, max_string: int = 8_192, max_depth: int = 10
) -> Sanitized:
    """在调用线程完成有界快照，避免排队后原始参数被修改或凭据落盘。"""
    result = Sanitized(None)
    remaining_chars, remaining_nodes = max_chars, max_nodes
    active: set[int] = set()

    def text(item: str) -> str:
        nonlocal remaining_chars
        if item.lower().startswith("data:image/"):
            result.redacted = True
            return "[IMAGE PAYLOAD OMITTED]"
        # 先对有限前缀执行正则，防止超长模型输出占用业务线程。
        budget = max(0, min(max_string, remaining_chars))
        clipped = item[:budget]
        if len(item) > budget:
            result.truncated = True
        remaining_chars -= len(clipped)
        safe = _PRIVATE_KEY.sub(REDACTED, clipped)
        safe = _BEARER.sub(lambda m: m[1] + " " + REDACTED, safe)
        safe = _LABELED_SECRET.sub(lambda m: m[1] + REDACTED, safe)
        safe = _URL_SECRET.sub(lambda m: m[1] + REDACTED, safe)
        safe = _KEY.sub(REDACTED, safe)
        safe = _JWT.sub(REDACTED, safe)
        result.redacted |= safe != clipped
        return safe + (TRUNCATED if len(item) > budget else "")

    def visit(item: Any, depth: int = 0, list_limit: int = 64) -> Any:
        nonlocal remaining_nodes
        remaining_nodes -= 1
        if remaining_nodes < 0 or remaining_chars <= 0 or depth > max_depth:
            result.truncated = True
            return TRUNCATED
        if item is None or type(item) is bool:
            return item
        if type(item) is str:
            return text(item)
        if type(item) in (int, float):
            if type(item) is float and not math.isfinite(item):
                return None
            if type(item) is int and item.bit_length() > 256:
                result.truncated = True
                return TRUNCATED
            return item
        if type(item) not in (dict, list, tuple):
            result.truncated = True
            return "[UNSUPPORTED VALUE]"
        identity = id(item)
        if identity in active:
            result.truncated = True
            return "[CIRCULAR VALUE]"
        active.add(identity)
        try:
            if type(item) is dict:
                method = item.get("method")
                if type(method) is str and method.startswith(("account/", "auth/", "login/")):
                    result.redacted = True
                    return {"method": text(method), "payload": REDACTED}
                output = {}
                for index, (key, child) in enumerate(item.items()):
                    if index >= 64 or remaining_nodes <= 0 or remaining_chars <= 0:
                        result.truncated = True
                        output["_truncated"] = True
                        break
                    if type(key) is not str:
                        result.truncated = True
                        continue
                    safe_key = text(key[:128])
                    normalized = re.sub(r"[^a-z0-9]", "", key[:128].lower())
                    if (
                        normalized in _SENSITIVE
                        or normalized.endswith(("password", "apikey", "secret"))
                        or normalized.endswith(("token", "credential", "credentials", "encryptedcontent"))
                    ):
                        result.redacted = True
                        output[safe_key] = REDACTED
                    else:
                        # 编辑计时协议最多 128 段，仍受整体字符和节点预算约束。
                        output[safe_key] = visit(child, depth + 1, 128 if key == "intervals" else 64)
                return output
            output = []
            for index, child in enumerate(item):
                if index >= list_limit or remaining_nodes <= 0 or remaining_chars <= 0:
                    result.truncated = True
                    output.append(TRUNCATED)
                    break
                output.append(visit(child, depth + 1))
            return output
        finally:
            active.remove(identity)

    result.value = visit(value)
    return result
