"""Safe authentication errors; no provider payloads or credentials in messages."""

from ..errors import BackendError

# 诊断只允许代码中定义的常量，不能把服务端正文、claims 或异常文本写入状态。
DIAGNOSTIC_REASONS = {
    "http_response": frozenset({"size_limit", "json_object"}),
    "token_response": frozenset({"json_object", "access_token", "refresh_token", "id_token",
                                  "token_type", "expires_in", "scope", "identity_missing",
                                  "earliest_refresh_at"}),
    "id_token": frozenset({"token_format", "signing_header", "signing_keys", "signing_key_match",
                            "signing_key_format", "claims_format", "authorized_party", "subject",
                            "nonce", "account_match", "signature", "expired", "not_yet_valid",
                            "audience", "issuer", "missing_claim", "issued_at"}),
}


def safe_diagnostic(value: object) -> dict[str, str] | None:
    """只复制完整匹配白名单的诊断；未知旧状态不推断原因，也不透传额外字段。"""
    if not isinstance(value, dict) or set(value) != {"stage", "reason"}:
        return None
    stage, reason = value["stage"], value["reason"]
    if (not isinstance(stage, str) or not isinstance(reason, str)
            or reason not in DIAGNOSTIC_REASONS.get(stage, ())):
        return None
    return {"stage": stage, "reason": reason}


class AuthError(BackendError):
    def __init__(self, message: str, *, code: str = "auth_required", diagnostic: dict | None = None):
        super().__init__(message)
        self.code = code
        self.diagnostic = safe_diagnostic(diagnostic)
