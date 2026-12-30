"""SA 自有 SIWC 授权客户端：负责登录、身份校验、凭据续期和退出。

主流程：login() 打开官方授权页 → _wait_callback() 接收授权码 →
_record() / _validate_id() 校验令牌与身份 → CredentialStore 保存凭据。
Worker 通过 access() 取得短期 access token；模型推理由执行适配器负责。
本模块不读取桌面 Codex 的登录缓存，也不在失败时切换账号或计费方式。
"""

import base64
import hashlib
import hmac
import http.client
import json
import math
import secrets
import time
import uuid
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socket import socket
from typing import NotRequired, Protocol, TypedDict
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt

from .errors import AuthError, safe_diagnostic
from .storage import CredentialStore

# ISSUER 是可信身份签发方；RESOURCE 是申请访问的 API，二者不能互换。
# 请求地址固定在代码中，不接受回调或 token 提供的新认证地址。
ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
AUTHORIZE = "/api/accounts/authorize"
TOKEN = "/api/accounts/oauth/token"
REVOKE = "/api/accounts/oauth/revoke"
JWKS = "/.well-known/jwks.json"
DISCOVERY = "/.well-known/openid-configuration"
# 身份登录与订阅使用是两件事：取得 ID token 后仍须检查 PLAN_SCOPE。
# offline_access 用于申请 refresh token，续期不依赖用户一直打开浏览器。
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
APP_NAME = "lazyhz-superagent"
# 只容忍签发方与本机之间少量 iat/nbf 时差；不用于延长凭据有效期。
ID_TOKEN_CLOCK_SKEW_SECONDS = 30
TERMINAL_REFRESH = frozenset(
    {
        "invalid_grant",
        "invalid_refresh_token",
        "token_expired",
        "refresh_token_expired",
        "refresh_token_invalidated",
        "refresh_token_reused",
    }
)
SUSPENSIONS = frozenset(
    {"auth_required", "access_denied", "rate_limited", "refresh_uncertain", "invalid_client", "invalid_response"}
)
STOP_MESSAGES = {
    "auth_required": "ChatGPT 授权已失效，请主动重新登录 SA。",
    "access_denied": "ChatGPT 权限或账号策略拒绝了请求，已暂停；请核对授权与官方限制。",
    "rate_limited": "ChatGPT 用量达到限制，已暂停新请求；请在 ChatGPT Settings → Usage 核对后再继续。",
    "refresh_uncertain": "无法确认凭据续期结果，已暂停；请主动重新登录，避免重复使用轮换凭据。",
    "invalid_client": "SIWC 客户端注册无效，已暂停；请检查注册配置。",
    "invalid_response": "SIWC 返回内容未通过校验，已暂停；请重新登录或检查兼容性。",
}


class _Registration(TypedDict):
    """已验证的身份。退出后保留账号和授权范围，清除可用凭据。"""

    subject: str
    email: str
    scopes: list[str]
    access_token: NotRequired[str]
    refresh_token: NotRequired[str]
    id_token: NotRequired[str]
    expires_at: NotRequired[float]
    earliest_refresh_at: NotRequired[float]
    refresh_pending: NotRequired[bool]


class _PendingRegistration(TypedDict):
    client_id: str
    host_id: str


class _AuthState(TypedDict):
    """持久化的认证状态，仅在持有凭据锁时读写。"""

    version: int
    host_id: str
    registrations: dict[str, _Registration]
    active: str | None
    suspended: str | None
    auth_epoch: int
    pending_registration: NotRequired[_PendingRegistration]
    suspension_diagnostic: NotRequired[dict[str, str]]


class AuthStatus(TypedDict):
    """允许展示给本机用户的认证摘要，不含可用于登录的凭据。"""

    authenticated: bool
    planAuthorized: bool
    suspended: bool
    reason: str | None
    diagnostic: dict[str, str] | None
    email: str
    subject: str
    registrationId: str | None
    expiresAt: float | None
    authEpoch: int


class _LogoutStatus(AuthStatus):
    remoteRevocationConfirmed: bool
    message: str


class _AuthRequest(Protocol):
    def __call__(
        self,
        method: str,
        path: str,
        fields: dict[str, str] | None = None,
        /,
    ) -> dict[str, object]: ...


def _suspension_error(state: _AuthState) -> AuthError:
    """根据已持久化的原因恢复暂停提示，旧记录缺少诊断时不推断。

    Args:
        state: 已确认暂停的本地授权状态。

    Returns:
        只含静态提示和允许的诊断码的认证异常。
    """
    reason = state["suspended"]
    diagnostic = safe_diagnostic(state.get("suspension_diagnostic"))
    message = STOP_MESSAGES.get(reason, STOP_MESSAGES["auth_required"])
    if diagnostic:
        message += f" 诊断：[{diagnostic['stage']}/{diagnostic['reason']}]。"
    return AuthError(message, code=reason, diagnostic=diagnostic)


@dataclass(frozen=True, repr=False)
class AccessGrant:
    """交给 WorkerRuntime 的凭据及账号绑定信息，不包含 refresh token。

    registration_id 标识应用注册，subject 标识已验证的账号；
    authorization_epoch 是本地授权版本，供运行中的 Worker 检测退出或重登。
    repr=False 避免常规对象打印泄露 token，不代表对象本身经过加密。
    """

    access_token: str = field(repr=False)
    registration_id: str
    subject: str
    authorization_epoch: int = 0


class _HttpFailure(AuthError):
    """只保留 HTTP 状态和允许识别的错误码，不传播服务端原始响应。"""

    def __init__(self, status: int, code: str = "") -> None:
        self.status = status
        self.provider_code = code if code in TERMINAL_REFRESH | {"invalid_client", "access_denied"} else ""
        super().__init__(f"OpenAI 授权服务返回 HTTP {status}，已停止本次请求。", code="auth_http_error")


def _request(method: str, path: str, fields: dict[str, str] | None = None) -> dict[str, object]:
    """访问固定的官方 HTTPS 入口，不跟随重定向、不自动重试或记录正文。

    Args:
        method: 与固定端点配对的请求方法。
        path: 认证服务的授权端点路径。
        fields: 可选的表单字段，仅用于本次请求。

    Returns:
        成功响应中的 JSON 对象，空响应返回空对象。

    Raises:
        AuthError: 入口无效、网络中断、服务拒绝或响应不符合预期。
    """
    if (method, path) not in {("GET", JWKS), ("GET", DISCOVERY), ("POST", TOKEN), ("POST", REVOKE)}:
        raise AuthError("拒绝访问非官方认证入口。", code="invalid_endpoint")
    connection = http.client.HTTPSConnection("auth.openai.com", timeout=20)
    try:
        body = urlencode(fields).encode("utf-8") if fields else None
        connection.request(
            method,
            path,
            body=body,
            headers={
                "Accept": "application/json",
                "User-Agent": "lazyhz-superagent/0.2.0",
                **({"Content-Type": "application/x-www-form-urlencoded"} if body else {}),
            },
        )
        response = connection.getresponse()
        # 多读一个字节用于判断是否超限，避免把异常大响应全部放入内存。
        raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise AuthError(
                "OpenAI 授权响应超过安全上限。",
                code="invalid_response",
                diagnostic={"stage": "http_response", "reason": "size_limit"},
            )
        try:
            value = json.loads(raw) if raw else {}
        except (ValueError, UnicodeError):
            value = None
        if response.status != 200:
            code = value.get("error") if isinstance(value, dict) else None
            if isinstance(code, dict):
                code = code.get("code")
            raise _HttpFailure(response.status, code if isinstance(code, str) else "")
        if not isinstance(value, dict):
            raise AuthError(
                "OpenAI 授权响应格式无效。",
                code="invalid_response",
                diagnostic={"stage": "http_response", "reason": "json_object"},
            )
        return value
    except (OSError, http.client.HTTPException):
        # 网络中断时无法确定授权码或 refresh token 是否已被服务端消费。
        # 此处不自动重试，由上层根据登录/续期场景决定如何恢复。
        raise AuthError("无法连接 OpenAI 授权服务，本次请求未自动重试。", code="network_error") from None
    finally:
        connection.close()


def _token(value: object, *, field: str | None = None) -> str:
    """检查凭据的长度和字符范围，身份和权限由后续步骤核验。

    Args:
        value: 服务返回的候选凭据。
        field: 对应的令牌字段名，仅用于生成安全诊断。

    Returns:
        通过格式检查的凭据原文。

    Raises:
        AuthError: 凭据为空、过长或包含非法字符。
    """
    if not isinstance(value, str) or not value or len(value) > 65536 or any(not 33 <= ord(c) <= 126 for c in value):
        raise AuthError(
            "OpenAI 返回的凭据格式无效。",
            code="invalid_response",
            diagnostic={"stage": "token_response", "reason": field} if field else None,
        )
    return value


def _registration(value: object) -> str:
    """校验已签发的客户端注册 ID，排除初次注册使用的固定入口。

    Args:
        value: 服务端响应或本地存储中的注册标识。

    Returns:
        格式有效的客户端注册 ID。

    Raises:
        AuthError: 标识的前缀、长度或字符范围不合法。
    """
    if (
        not isinstance(value, str)
        or not value.startswith("oaiapp_")
        or len(value) > 256
        or not value.isascii()
        or not all(c.isalnum() or c in "_-" for c in value)
    ):
        raise AuthError("OpenAI 未返回有效的客户端注册 ID。", code="invalid_response")
    return value


def _identity_error(error: Exception, stage: str) -> AuthError:
    """将身份验证失败转换为静态诊断，避免泄露令牌和原始响应。

    Args:
        error: 校验过程中的原始异常。
        stage: 没有专用错误码时使用的校验阶段。

    Returns:
        仅含白名单原因的认证错误。
    """
    reason = stage
    for error_type, category in (
        (jwt.InvalidSignatureError, "signature"),
        (jwt.ExpiredSignatureError, "expired"),
        (jwt.ImmatureSignatureError, "not_yet_valid"),
        (jwt.InvalidAudienceError, "audience"),
        (jwt.InvalidIssuerError, "issuer"),
        (jwt.MissingRequiredClaimError, "missing_claim"),
        (jwt.InvalidIssuedAtError, "issued_at"),
    ):
        if isinstance(error, error_type):
            reason = category
            break
    return AuthError(
        f"OpenAI 身份校验失败 [{reason}]，未激活此账号。此错误仅表示本次身份校验未通过，请勿关闭校验后重试。",
        code="invalid_identity",
        diagnostic={"stage": "id_token", "reason": reason},
    )


def _validate_id(
    token: str,
    client_id: str,
    *,
    nonce: str | None = None,
    subject: str | None = None,
    request: _AuthRequest = _request,
) -> dict[str, object]:
    """按固定的官方密钥来源和算法验证 ID token，再核对账号绑定。

    Args:
        token: 本次返回的 ID token。
        client_id: 当前应用注册 ID。
        nonce: 新登录时绑定浏览器授权的随机值。
        subject: 重登或续期时原账号的身份标识。
        request: 获取官方公钥的请求函数。

    Returns:
        已通过校验的身份声明。

    Raises:
        AuthError: 取公钥失败或身份校验未通过。
    """
    reason = "token_format"
    try:
        # 此时 header 尚不可信，只用于在固定官方 JWKS 中选择候选公钥。
        header = jwt.get_unverified_header(token)
        reason = "signing_header"
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise ValueError("header")
        reason = "signing_keys"
        keys = request("GET", JWKS).get("keys")
        if not isinstance(keys, list) or not 1 <= len(keys) <= 64:
            raise ValueError("keys")
        reason = "signing_key_match"
        matching = [
            key
            for key in keys
            if isinstance(key, dict)
            and key.get("kid") == header["kid"]
            and key.get("kty") == "RSA"
            and key.get("use", "sig") == "sig"
            and key.get("alg", "RS256") == "RS256"
        ]
        if len(matching) != 1:
            raise ValueError("key")
        reason = "signing_key_format"
        key = jwt.PyJWK.from_dict(matching[0], algorithm="RS256").key
        reason = "claims_format"
        # PyJWT 同时验证签名、签发方、接收方及时间字段，不能只做 JWT 解码。
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=ISSUER,
            leeway=ID_TOKEN_CLOCK_SKEW_SECONDS,
            options={"require": ["iss", "sub", "aud", "exp", "iat"]},
        )
        # PyJWT 的 leeway 同时作用于 exp，因此在签名与 claims 校验后再次严格核对
        # exp。只接受尚未过期的身份令牌，iat/nbf 容差不能成为延长有效期的理由。
        if int(claims["exp"]) <= time.time():
            raise jwt.ExpiredSignatureError("Signature has expired")
        # aud 可以是字符串或数组，均须包含本应用的 client ID。
        # 多接收方或显式带有 azp 时，授权方也必须是本应用，避免串用其他应用的 token。
        reason = "authorized_party"
        audience = claims["aud"]
        multiple_audiences = isinstance(audience, list) and len(audience) > 1
        if (multiple_audiences or "azp" in claims) and claims.get("azp") != client_id:
            raise ValueError("authorized party")
        reason = "subject"
        if not isinstance(claims["sub"], str) or not claims["sub"]:
            raise ValueError("subject")
        reason = "nonce"
        if nonce is not None and (
            not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(claims["nonce"], nonce)
        ):
            raise ValueError("nonce")
        reason = "account_match"
        if subject is not None and not hmac.compare_digest(claims["sub"], subject):
            raise ValueError("subject")
        return claims
    except (jwt.PyJWTError, ValueError, TypeError, KeyError) as exc:
        raise _identity_error(exc, reason) from None


def _parse_callback_query(query: str, expected_state: str) -> dict[str, str] | None:
    """校验回调与本次登录的关联，拒绝可能被不同解析器歧义解释的重复字段。

    Args:
        query: 浏览器回调的原始查询字符串。
        expected_state: 本次发起登录时生成的随机值。

    Returns:
        每个字段恰好对应一个值的参数表。无效回调返回 None，继续等待。
    """
    try:
        fields = parse_qs(query, keep_blank_values=True, max_num_fields=16)
    except ValueError:
        return None
    if any(len(values) != 1 for values in fields.values()):
        return None
    state = fields.get("state")
    if not state or not state[0].isascii() or not hmac.compare_digest(state[0], expected_state):
        return None
    return {key: values[0] for key, values in fields.items()}


def _callback_parameters(
    request: BaseHTTPRequestHandler,
    expected_state: str,
    received: bool,
) -> dict[str, str] | None:
    """仅解析首次有效的本机回调，拒绝绝对 URL 和端口不匹配的请求。

    Args:
        request: 本地 HTTP 服务收到的请求。
        expected_state: 当前登录发起时生成的状态值。
        received: 是否已接收过有效回调。

    Returns:
        通过请求来源与状态校验的参数，其他请求返回空值。
    """
    parts = urlsplit(request.path)
    expected_host = f"127.0.0.1:{request.server.server_port}"
    local_callback = (
        request.client_address[0] == "127.0.0.1"
        and request.headers.get("Host") == expected_host
        and parts.path == "/auth/callback"
        and not parts.scheme
        and not parts.netloc
        and not parts.fragment
        and len(request.path) < 16384
    )
    if not local_callback or received:
        return None
    return _parse_callback_query(parts.query, expected_state)


def _wait_callback(
    parameters: dict[str, str],
    *,
    open_browser: Callable[[str], bool],
    timeout: float,
) -> dict[str, str]:
    """启动本机回调服务并等待一次有效授权结果，此时尚未验证身份。

    Args:
        parameters: 授权请求参数，原地写入实际监听端口对应的 redirect_uri 供兑换时复用。
        open_browser: 打开授权页并报告是否成功的函数。
        timeout: 等待回调的秒数。

    Returns:
        包含授权码且匹配本次登录的回调参数。

    Raises:
        AuthError: 浏览器无法打开、超时、授权被拒绝或回调缺少授权码。
    """
    result: dict[str, str] = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            pass  # 禁用 HTTP 默认访问日志，防止回调 URL 中的授权码等信息进入日志。

        def do_GET(self) -> None:
            """只接收首次有效的本地回调，拒绝绝对 URL 或不同端口的请求。"""
            self.connection.settimeout(2)
            params = _callback_parameters(self, parameters["state"], bool(result))
            valid = params is not None
            if params is not None:
                result.update(params)
            # 浏览器收到 200 只代表回调已接收，身份验证与凭据保存仍由 login() 继续完成。
            body = (
                "授权回调已收到，SA 将继续校验身份；最终登录结果请查看启动 SA 的终端。" if valid else "无效的授权回调。"
            ).encode("utf-8")
            self.send_response(200 if valid else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

    class Server(HTTPServer):
        allow_reuse_address = False

        def get_request(self) -> tuple[socket, tuple[str, int]]:
            connection, address = super().get_request()
            connection.settimeout(2)
            return connection, address

        def handle_error(self, request: socket, client_address: tuple[str, int]) -> None:
            pass  # 不把请求和不可信回调数据打印到终端；上层仍会得到超时或授权错误。

    # 端口 0 由操作系统分配可用端口；先开始监听，再让浏览器访问授权页。
    with Server(("127.0.0.1", 0), Callback) as server:
        server.timeout = 0.25
        parameters["redirect_uri"] = f"http://127.0.0.1:{server.server_port}/auth/callback"
        if not open_browser(f"{ISSUER}{AUTHORIZE}?{urlencode(parameters)}"):
            raise AuthError("无法打开系统浏览器；请在可用桌面会话中重新登录。", code="browser_unavailable")
        # 等待时使用单调时钟，不受用户调整系统日期的影响。
        deadline = time.monotonic() + timeout
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if not result:
        raise AuthError("本次登录等待超时，未修改已有授权。", code="login_timeout")
    if result.get("error"):
        raise AuthError("用户取消或 OpenAI 拒绝了本次授权，未修改已有授权。", code="consent_denied")
    if not result.get("code"):
        raise AuthError("授权回调缺少授权码。", code="invalid_response")
    return result


class SiwcAuth:
    """管理受保护的账号注册记录，串行修改凭据并向调用方提供授权状态。"""

    def __init__(
        self,
        root: Path,
        *,
        request: _AuthRequest | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        # 网络请求与时间可注入，使回归测试不依赖真实账号，也无需等待令牌自然到期。
        self.store = CredentialStore(root)
        self._request = request or _request
        self._clock = clock

    def _state(self) -> _AuthState:
        """在凭据锁内读取状态，首次使用时持久化本机身份。

        Returns:
            核对过注册记录并过滤诊断字段的凭据状态。

        Raises:
            AuthError: 本机身份、授权版本或注册记录无效。
        """
        state = self.store.read()
        if state is None:
            # host_id 随首次状态一起持久化；后续登录复用，不能每次启动都生成新主机身份。
            state = {
                "version": 1,
                "host_id": "urn:uuid:" + str(uuid.uuid4()),
                "registrations": {},
                "active": None,
                "suspended": None,
                "auth_epoch": 0,
            }
            self.store.write(state)
        if (
            not isinstance(state.get("registrations"), dict)
            or not isinstance(state.get("auth_epoch"), int)
            or isinstance(state["auth_epoch"], bool)
            or state["auth_epoch"] < 0
            or not isinstance(state.get("host_id"), str)
            or not state["host_id"].startswith("urn:uuid:")
            or state.get("suspended") not in (None, *SUSPENSIONS)
        ):
            raise AuthError("SIWC 凭据状态无效，已停止使用。", code="storage_error")
        try:
            uuid.UUID(state["host_id"][9:])
            pending = state.get("pending_registration")
            if pending is not None:
                if (
                    not isinstance(pending, dict)
                    or set(pending) != {"client_id", "host_id"}
                    or pending["host_id"] != state["host_id"]
                ):
                    raise ValueError("pending registration")
                _registration(pending["client_id"])
            if state.get("active") is not None and state["active"] not in state["registrations"]:
                raise ValueError("registration")
            for client, record in state["registrations"].items():
                _registration(client)
                if (
                    not isinstance(record, dict)
                    or not isinstance(record.get("subject"), str)
                    or not record["subject"]
                    or not isinstance(record.get("email"), str)
                    or not isinstance(record.get("scopes"), list)
                    or not all(isinstance(scope, str) for scope in record["scopes"])
                ):
                    raise ValueError("record")
                if record.get("access_token"):
                    for key in ("access_token", "refresh_token", "id_token"):
                        _token(record[key])
                    expires = record.get("expires_at")
                    if isinstance(expires, bool) or not isinstance(expires, (int, float)) or not math.isfinite(expires):
                        raise ValueError("expiry")
        except (ValueError, KeyError, TypeError, AuthError):
            raise AuthError("SIWC 凭据状态无效，已停止使用。", code="storage_error") from None
        # 新字段可选，兼容 version=1 的旧记录；不可信诊断直接忽略，不影响原有安全暂停。
        diagnostic = safe_diagnostic(state.get("suspension_diagnostic"))
        if state.get("suspended") and diagnostic:
            state["suspension_diagnostic"] = diagnostic
        else:
            state.pop("suspension_diagnostic", None)
        return state

    @staticmethod
    def _summary(state: _AuthState) -> AuthStatus:
        """构造不含 token 的本地摘要。

        authenticated 只表示本地存在 access token，不证明它未过期、未被远端撤销，
        也不证明模型可调用。实际取用还须经过 access() 的检查。

        Args:
            state: 在凭据锁内读取的授权状态。

        Returns:
            当前账号的本地授权摘要。
        """
        record = state["registrations"].get(state.get("active"), {})
        return {
            "authenticated": bool(record.get("access_token")),
            "planAuthorized": PLAN_SCOPE in record.get("scopes", []),
            "suspended": bool(state.get("suspended")),
            "reason": state.get("suspended"),
            "diagnostic": safe_diagnostic(state.get("suspension_diagnostic")) if state.get("suspended") else None,
            "email": record.get("email", ""),
            "subject": record.get("subject", ""),
            "registrationId": state.get("active"),
            "expiresAt": record.get("expires_at"),
            "authEpoch": state["auth_epoch"],
        }

    def status(self) -> AuthStatus:
        """查看本地授权状态，不访问网络，首次读取时可能初始化元数据。

        Returns:
            不含凭据的状态摘要。
        """
        with self.store.lock():
            return self._summary(self._state())

    def check_active(self, registration_id: str, subject: str, authorization_epoch: int | None = None) -> None:
        """复核 Worker 的账号及授权版本，不续期也不请求网络。

        Args:
            registration_id: 执行开始时绑定的注册标识。
            subject: 已校验的账号主体。
            authorization_epoch: 执行开始时的授权版本，省略时仅核对身份及可用性。

        Raises:
            AuthError: 账号已更换、权限已暂停或版本已发生变化。
        """
        with self.store.lock():
            state = self._state()
            current = self._summary(state)
            if state.get("suspended"):
                raise _suspension_error(state)
            if (
                not current["authenticated"]
                or not current["planAuthorized"]
                or current["registrationId"] != registration_id
                or current["subject"] != subject
                or (authorization_epoch is not None and current["authEpoch"] != authorization_epoch)
            ):
                raise AuthError("运行期间 SA 授权或账号已改变，已停止使用旧会话。", code="auth_changed")

    def _record(
        self,
        response: dict[str, object],
        client: str,
        *,
        nonce: str | None = None,
        previous: _Registration | None = None,
    ) -> _Registration:
        """校验令牌响应并构建新记录，交由调用方在锁内保存。

        Args:
            response: 授权码兑换或续期响应。
            client: 当前注册标识。
            nonce: 首次授权时绑定的随机数。
            previous: 续期前的已验证记录，首次授权时为空。

        Returns:
            校验后的账号、令牌和下次允许续期的时间。

        Raises:
            AuthError: 身份、凭据或有效期无法验证。
        """
        previous = previous or {}
        if not isinstance(response, dict):
            raise AuthError(
                "OpenAI 授权响应格式无效。",
                code="invalid_response",
                diagnostic={"stage": "token_response", "reason": "json_object"},
            )
        access = _token(response.get("access_token"), field="access_token")
        refresh = _token(response.get("refresh_token"), field="refresh_token")
        token_type = response.get("token_type")
        if not isinstance(token_type, str) or token_type.lower() != "bearer":
            raise AuthError(
                "OpenAI 未返回 Bearer 凭据。",
                code="invalid_response",
                diagnostic={"stage": "token_response", "reason": "token_type"},
            )
        expires = response.get("expires_in")
        if isinstance(expires, bool) or not isinstance(expires, (int, float)) or not 0 < expires <= 86400:
            raise AuthError(
                "OpenAI 返回的凭据有效期无效。",
                code="invalid_response",
                diagnostic={"stage": "token_response", "reason": "expires_in"},
            )
        scope = response.get("scope", " ".join(previous.get("scopes", [])))
        if not isinstance(scope, str):
            raise AuthError(
                "OpenAI 返回的授权范围无效。",
                code="invalid_response",
                diagnostic={"stage": "token_response", "reason": "scope"},
            )
        claims = None
        if response.get("id_token") is not None:
            id_token = _token(response["id_token"], field="id_token")
            claims = _validate_id(id_token, client, nonce=nonce, subject=previous.get("subject"), request=self._request)
        elif nonce is not None or not previous.get("subject"):
            raise AuthError(
                "OpenAI 未返回可验证的账号身份。",
                code="invalid_identity",
                diagnostic={"stage": "token_response", "reason": "identity_missing"},
            )
        else:
            # 续期未返回新的 ID token 时，保留先前验证的身份和重登提示；
            # 首次登录缺少 ID token 已由上一分支拒绝，不能借此跳过身份校验。
            id_token = previous["id_token"]
        earliest = response.get("earliest_refresh_at", 0)
        if isinstance(earliest, bool) or not isinstance(earliest, (int, float)) or not math.isfinite(earliest):
            raise AuthError(
                "OpenAI 返回的续期时间无效。",
                code="invalid_response",
                diagnostic={"stage": "token_response", "reason": "earliest_refresh_at"},
            )
        email = claims.get("email", "") if claims else previous.get("email", "")
        if not isinstance(email, str) or len(email) > 512 or any(ord(c) < 32 for c in email):
            email = ""
        # 本地最多缓存一小时，并尊重更短的服务端有效期，不延长凭据寿命。
        return {
            "subject": claims["sub"] if claims else previous["subject"],
            "email": email,
            "access_token": access,
            "refresh_token": refresh,
            "id_token": id_token,
            "scopes": sorted(set(scope.split())),
            "expires_at": self._clock() + min(expires, 3600),
            "earliest_refresh_at": earliest,
            "refresh_pending": False,
        }

    def login(
        self,
        open_browser: Callable[[str], bool] = webbrowser.open,
        *,
        timeout: float = 300,
        new_account: bool = False,
    ) -> AuthStatus:
        """完成一次用户主动授权；身份校验成功且本地状态未被其他操作改变后才激活账号。

        new_account=False 时优先复用当前账号，没有当前账号时复用尚未完成校验的注册 ID。
        pending_registration 只表示官方已签发 client ID，绝不表示账号已验证或已登录。
        Args:
            open_browser: 在本地打开授权页面的回调。
            timeout: 等待回调的秒数，最长 600 秒。
            new_account: 为 True 时发起新的账号注册，不复用当前账号。

        Returns:
            已激活账号的本地摘要，不代表模型调用已成功。

        Raises:
            ValueError: 等待时间超出允许范围。
            AuthError: 授权或身份校验失败，或当前授权状态已改变。
        """
        if not 0 < timeout <= 600:
            raise ValueError("登录等待时间必须大于 0 且不超过 600 秒")
        # login 锁防止同时打开多次授权；普通状态锁只保护读写和兑换过程，
        # 不覆盖用户在浏览器中的等待时间，让状态查看、退出等操作仍能执行。
        with self.store.lock("login", timeout=1):
            with self.store.lock():
                state = self._state()
                epoch = state["auth_epoch"]
                client = None if new_account else state.get("active")
                if not new_account and client is None:
                    client = (state.get("pending_registration") or {}).get("client_id")
                previous = state["registrations"].get(client, {})
                host_id = state["host_id"]
            # PKCE：浏览器只带 verifier 的摘要，兑换授权码时再提交本机保留的原值。
            # nonce 用于核对 ID token；parameters 中的 state 用于核对浏览器回调。
            verifier = secrets.token_urlsafe(48)
            nonce = secrets.token_urlsafe(32)
            parameters = {
                "client_id": client or "dynamic_agent_client",
                "ext_agent_host_id": host_id,
                "response_type": "code",
                "scope": SCOPES,
                "resource": RESOURCE,
                "state": secrets.token_urlsafe(32),
                "nonce": nonce,
                "code_challenge_method": "S256",
                "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                .rstrip(b"=")
                .decode(),
            }
            if not client:
                parameters["agent_name_hint"] = APP_NAME
            elif previous.get("id_token"):
                parameters["id_token_hint"] = previous["id_token"]
            if previous and PLAN_SCOPE not in previous.get("scopes", []):
                parameters["prompt"] = "consent"
            result = _wait_callback(parameters, open_browser=open_browser, timeout=timeout)
            # 首次注册从回调取得 issued client ID；重登可省略，但不能返回另一个注册 ID。
            issued = _registration(result.get("client_id", client))
            if client and issued != client:
                raise AuthError("返回的客户端注册与所选账号不一致，未更新凭据。", code="invalid_identity")
            with self.store.lock():
                state = self._state()
                # 等待期间若退出或暂停，拒绝用迟到的回调重新激活旧授权。
                if state["auth_epoch"] != epoch:
                    raise AuthError("等待登录期间授权状态已改变，请重新发起登录。", code="auth_changed")
                if client is None:
                    # 回调已验证 state，但尚未验证账号。先单独保存 issued ID，兑换或身份校验
                    # 失败后复用这个注册；不保存回调 code、token、claims，也不改已有 active。
                    state["pending_registration"] = {"client_id": issued, "host_id": host_id}
                    self.store.write(state)
                response = self._request(
                    "POST",
                    TOKEN,
                    {
                        "grant_type": "authorization_code",
                        "client_id": issued,
                        "code": _token(result["code"]),
                        "code_verifier": verifier,
                        "redirect_uri": parameters["redirect_uri"],
                        "resource": RESOURCE,
                    },
                )
                record = self._record(response, issued, nonce=nonce, previous=previous)
                existing = state["registrations"].get(issued)
                if existing and existing.get("subject") != record["subject"]:
                    raise AuthError("账号与已有客户端注册不一致，未覆盖凭据。", code="invalid_identity")
                # 全部校验通过后才写入；递增授权版本，使旧 Worker 能发现重登。
                state["registrations"][issued] = record
                state.update(active=issued, suspended=None, auth_epoch=epoch + 1)
                state.pop("suspension_diagnostic", None)
                if (state.get("pending_registration") or {}).get("client_id") == issued:
                    state.pop("pending_registration", None)
                self.store.write(state)
                return self._summary(state)

    def _suspend_after_refresh_failure(self, state: _AuthState, record: _Registration, exc: AuthError) -> None:
        """在凭据锁内保存暂停原因并推进授权版本，只在凭据明确失效时删除令牌。

        Args:
            state: 当前授权状态，原地更新后写入受保护存储。
            record: 正在续期的注册记录，与 state 共享同一对象。
            exc: 续期请求或响应校验抛出的认证错误。

        Raises:
            AuthError: 无法持久化暂停状态。
        """
        # 明确失效时清除可用凭据；其他不确定结果保留记录但暂停使用。
        reason = "refresh_uncertain"
        if isinstance(exc, _HttpFailure) and exc.provider_code in TERMINAL_REFRESH:
            for key in ("access_token", "refresh_token", "id_token"):
                record.pop(key, None)
            reason = "auth_required"
        elif isinstance(exc, _HttpFailure) and exc.provider_code == "invalid_client":
            reason = "invalid_client"
        elif exc.code in ("invalid_identity", "invalid_response"):
            reason = "invalid_response"
        state["suspended"] = reason
        diagnostic = safe_diagnostic(exc.diagnostic)
        if diagnostic:
            state["suspension_diagnostic"] = diagnostic
        else:
            state.pop("suspension_diagnostic", None)
        state["auth_epoch"] += 1
        self.store.write(state)

    def access(self) -> AccessGrant:
        """为一次 Worker 执行获取可用凭据，必要时在锁内续期。

        同一注册的多个 Worker 共用续期结果；refresh token 始终留在认证模块。
        暂停、无订阅权限或刷新结果不明确时直接拒绝，不自动换账号重试。

        Returns:
            当时的授权快照，运行时仍须调用 check_active() 感知后续授权变化。

        Raises:
            AuthError: 授权不可用或无法安全完成续期。
        """
        with self.store.lock():
            state = self._state()
            reason = state.get("suspended")
            if reason:
                raise _suspension_error(state)
            client = state.get("active")
            record = state["registrations"].get(client)
            if not record or not record.get("access_token"):
                raise AuthError("请先通过 SA 的 Sign in with ChatGPT 登录并授权订阅额度。")
            if PLAN_SCOPE not in record.get("scopes", []):
                raise AuthError("已登录，但未授权 SA 使用 ChatGPT 订阅额度。", code="plan_not_authorized")
            if record.get("refresh_pending"):
                # 上次进程可能在服务端轮换成功、本地保存完成之前退出；
                # 不能重新发送旧 refresh token，只能暂停并由用户重新授权。
                state["suspended"] = "refresh_uncertain"
                state.pop("suspension_diagnostic", None)
                self.store.write(state)
                raise AuthError(STOP_MESSAGES["refresh_uncertain"], code="refresh_uncertain")
            now = self._clock()
            # 提前 60 秒检查续期，给进程启动留出时间，但不早于服务端允许的时间。
            if record["expires_at"] <= now + 60:
                if now < record.get("earliest_refresh_at", 0):
                    raise AuthError("尚未到 OpenAI 允许的续期时间，暂不启动新任务。", code="refresh_not_due")
                # 先持久化“续期中”再发送请求，确保进程崩溃后也能识别结果不明的刷新。
                record["refresh_pending"] = True
                self.store.write(state)
                try:
                    response = self._request(
                        "POST",
                        TOKEN,
                        {
                            "grant_type": "refresh_token",
                            "client_id": client,
                            "refresh_token": record["refresh_token"],
                            "resource": RESOURCE,
                        },
                    )
                    replacement = self._record(response, client, previous=record)
                except AuthError as exc:
                    self._suspend_after_refresh_failure(state, record, exc)
                    raise _suspension_error(state) from None
                # 原子保存轮换后的整组凭据；正常续期保持 auth_epoch，不打断原账号任务。
                state["registrations"][client] = record = replacement
                self.store.write(state)
                if PLAN_SCOPE not in record["scopes"]:
                    raise AuthError("OpenAI 续期结果已不包含订阅使用权限，已停止请求。", code="plan_not_authorized")
            return AccessGrant(record["access_token"], client, record["subject"], state["auth_epoch"])

    def suspend(self, reason: str) -> None:
        """在锁内保存暂停原因并推进授权版本，运行时据此停止旧回合。

        Args:
            reason: 已确认的授权错误类别，未识别的值按需要重新授权处理。
        """
        if reason not in SUSPENSIONS:
            reason = "auth_required"
        with self.store.lock():
            state = self._state()
            state["suspended"] = reason
            state.pop("suspension_diagnostic", None)
            state["auth_epoch"] += 1
            self.store.write(state)

    def resume_after_rate_limit(self, expected_epoch: int) -> AuthStatus:
        """仅供用户明确确认后调用：解除本地额度暂停，不验证远端额度、不请求或重放任务。

        过期凭据仍由下一次正常 access() 处理。

        Args:
            expected_epoch: 用户确认时对应的授权版本。

        Returns:
            已解除本地暂停的账号摘要。

        Raises:
            TypeError: 版本号不是整数。
            ValueError: 版本号为负数。
            AuthError: 版本已变更或账号不具备恢复条件。
        """
        if isinstance(expected_epoch, bool) or not isinstance(expected_epoch, int):
            raise TypeError("expected_epoch 必须是整数")
        if expected_epoch < 0:
            raise ValueError("expected_epoch 不能为负数")
        with self.store.lock():
            state = self._state()
            if state["auth_epoch"] != expected_epoch:
                raise AuthError("授权状态已改变，请重新核对当前暂停原因。", code="auth_changed")
            if state.get("suspended") != "rate_limited":
                raise AuthError("仅能解除用户已确认的额度暂停，当前暂停状态不允许此操作。", code="resume_not_allowed")
            record = state["registrations"].get(state.get("active"), {})
            if not record.get("access_token"):
                raise AuthError("没有可恢复的已验证账号，请先重新登录 SA。", code="auth_required")
            if PLAN_SCOPE not in record.get("scopes", []):
                raise AuthError("当前账号未授权 SA 使用订阅额度，不能解除暂停。", code="plan_not_authorized")
            if record.get("refresh_pending", False) is not False:
                raise AuthError("凭据续期结果尚不明确，不能通过额度确认恢复。", code="refresh_uncertain")
            state["suspended"] = None
            state.pop("suspension_diagnostic", None)
            state["auth_epoch"] += 1
            self.store.write(state)
            return self._summary(state)

    def logout(self) -> _LogoutStatus:
        """先暂停本地授权，再尝试远端撤销。未能确认远端撤销时仍清除本地令牌。

        Returns:
            退出后的账号摘要、远端撤销确认标记和提示信息。

        Raises:
            AuthError: 受保护存储不可用。
        """
        with self.store.lock():
            state = self._state()
            client = state.get("active")
            record = state["registrations"].get(client, {})
            refresh = record.get("refresh_token")
            # 先记录本地停用；即使远端请求中断，下一次取凭据也必须失败。
            state["suspended"] = "auth_required"
            state.pop("suspension_diagnostic", None)
            state["auth_epoch"] += 1
            self.store.write(state)
            confirmed = not bool(refresh)
            if refresh:
                try:
                    discovery = self._request("GET", DISCOVERY)
                    # 即使地址来自官方 discovery，也要求与已固定的 issuer/撤销入口一致。
                    if discovery.get("issuer") != ISSUER or discovery.get("revocation_endpoint") != ISSUER + REVOKE:
                        raise AuthError("OpenAI 撤销入口校验失败。", code="invalid_endpoint")
                    self._request(
                        "POST", REVOKE, {"token": refresh, "token_type_hint": "refresh_token", "client_id": client}
                    )
                    confirmed = True
                except AuthError:
                    confirmed = False
            # 保留注册 ID 和已验证的身份，供用户后续重登；移除可用于认证的凭据。
            for key in ("access_token", "refresh_token", "id_token", "refresh_pending", "expires_at"):
                record.pop(key, None)
            self.store.write(state)
            return {
                **self._summary(state),
                "remoteRevocationConfirmed": confirmed,
                "message": "已退出并撤销授权会话。"
                if confirmed
                else "已在本机退出，但未确认远端撤销；请在 ChatGPT 设置中断开 SA。",
            }
