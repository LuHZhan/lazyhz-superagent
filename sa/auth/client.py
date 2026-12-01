"""Official SIWC public-client OAuth, protected sessions, and explicit stop conditions."""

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
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt

from .errors import AuthError
from .storage import CredentialStore


ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
AUTHORIZE = "/api/accounts/authorize"
TOKEN = "/api/accounts/oauth/token"
REVOKE = "/api/accounts/oauth/revoke"
JWKS = "/.well-known/jwks.json"
DISCOVERY = "/.well-known/openid-configuration"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
APP_NAME = "lazyhz-superagent"
TERMINAL_REFRESH = frozenset({"invalid_grant", "invalid_refresh_token", "token_expired",
                            "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused"})
SUSPENSIONS = frozenset({"auth_required", "access_denied", "rate_limited", "refresh_uncertain",
                        "invalid_client", "invalid_response"})
STOP_MESSAGES = {
    "auth_required": "ChatGPT 授权已失效，请主动重新登录 SA。",
    "access_denied": "ChatGPT 权限或账号策略拒绝了请求，已暂停；请核对授权与官方限制。",
    "rate_limited": "ChatGPT 用量达到限制，已暂停新请求；请在 ChatGPT Settings → Usage 核对后再继续。",
    "refresh_uncertain": "无法确认凭据续期结果，已暂停；请主动重新登录，避免重复使用轮换凭据。",
    "invalid_client": "SIWC 客户端注册无效，已暂停；请检查注册配置。",
    "invalid_response": "SIWC 返回内容未通过校验，已暂停；请重新登录或检查兼容性。",
}


@dataclass(frozen=True, repr=False)
class AccessGrant:
    access_token: str = field(repr=False)
    registration_id: str
    subject: str
    authorization_epoch: int = 0


class _HttpFailure(AuthError):
    def __init__(self, status: int, code: str = ""):
        self.status = status
        self.provider_code = code if code in TERMINAL_REFRESH | {"invalid_client", "access_denied"} else ""
        super().__init__(f"OpenAI 授权服务返回 HTTP {status}，已停止本次请求。", code="auth_http_error")


def _request(method: str, path: str, fields: dict | None = None) -> dict:
    """HTTPS only, fixed official host, no redirects/proxy discovery/body logging."""
    if (method, path) not in {("GET", JWKS), ("GET", DISCOVERY), ("POST", TOKEN), ("POST", REVOKE)}:
        raise AuthError("拒绝访问非官方认证入口。", code="invalid_endpoint")
    connection = http.client.HTTPSConnection("auth.openai.com", timeout=20)
    try:
        body = urlencode(fields).encode("utf-8") if fields else None
        connection.request(method, path, body=body, headers={
            "Accept": "application/json", "User-Agent": "lazyhz-superagent/0.2.0",
            **({"Content-Type": "application/x-www-form-urlencoded"} if body else {}),
        })
        response = connection.getresponse()
        raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise AuthError("OpenAI 授权响应超过安全上限。", code="invalid_response")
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
            raise AuthError("OpenAI 授权响应格式无效。", code="invalid_response")
        return value
    except (OSError, http.client.HTTPException):
        raise AuthError("无法连接 OpenAI 授权服务，本次请求未自动重试。", code="network_error") from None
    finally:
        connection.close()


def _token(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 65536 or any(not 33 <= ord(c) <= 126 for c in value):
        raise AuthError("OpenAI 返回的凭据格式无效。", code="invalid_response")
    return value


def _registration(value: object) -> str:
    if (not isinstance(value, str) or not value.startswith("oaiapp_") or len(value) > 256
            or not value.isascii() or not all(c.isalnum() or c in "_-" for c in value)):
        raise AuthError("OpenAI 未返回有效的客户端注册 ID。", code="invalid_response")
    return value


def _validate_id(token: str, client_id: str, *, nonce: str | None = None,
                 subject: str | None = None, request=_request) -> dict:
    """Never trust token-supplied jku/x5u/alg to choose a validation key or endpoint."""
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise ValueError("header")
        keys = request("GET", JWKS).get("keys")
        if not isinstance(keys, list) or not 1 <= len(keys) <= 64:
            raise ValueError("keys")
        matching = [key for key in keys if isinstance(key, dict) and key.get("kid") == header["kid"]
                    and key.get("kty") == "RSA" and key.get("use", "sig") == "sig"
                    and key.get("alg", "RS256") == "RS256"]
        if len(matching) != 1:
            raise ValueError("key")
        key = jwt.PyJWK.from_dict(matching[0], algorithm="RS256").key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=client_id, issuer=ISSUER,
                            options={"require": ["iss", "sub", "aud", "exp", "iat"], "strict_aud": True})
        if not isinstance(claims["sub"], str) or not claims["sub"]:
            raise ValueError("subject")
        if nonce is not None and (not isinstance(claims.get("nonce"), str)
                                  or not hmac.compare_digest(claims["nonce"], nonce)):
            raise ValueError("nonce")
        if subject is not None and not hmac.compare_digest(claims["sub"], subject):
            raise ValueError("subject")
        return claims
    except (jwt.PyJWTError, ValueError, TypeError, KeyError):
        raise AuthError("OpenAI 身份校验失败，未激活此账号。", code="invalid_identity") from None


def _wait_callback(parameters: dict, *, open_browser, timeout: float) -> dict:
    result: dict = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass  # OAuth codes and ID token hints must never enter logs.

        def do_GET(self):
            self.connection.settimeout(2)
            parts = urlsplit(self.path)
            expected_host = f"127.0.0.1:{self.server.server_port}"
            valid = (self.client_address[0] == "127.0.0.1" and self.headers.get("Host") == expected_host
                     and parts.path == "/auth/callback" and not parts.scheme and not parts.netloc
                     and not parts.fragment and len(self.path) < 16384 and not result)
            try:
                query = parse_qs(parts.query, keep_blank_values=True, max_num_fields=16)
            except ValueError:
                query = {}
            state = query.get("state", [])
            valid = valid and len(state) == 1 and state[0].isascii() and hmac.compare_digest(state[0], parameters["state"])
            valid = valid and all(len(items) == 1 for items in query.values())
            if valid:
                result.update({key: values[0] for key, values in query.items()})
            body = ("授权回调已收到，可以返回 SA。" if valid else "无效的授权回调。").encode("utf-8")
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

        def get_request(self):
            connection, address = super().get_request()
            connection.settimeout(2)
            return connection, address

        def handle_error(self, request, client_address):
            pass  # Never print requests or untrusted callback data.

    with Server(("127.0.0.1", 0), Callback) as server:
        server.timeout = 0.25
        parameters["redirect_uri"] = f"http://127.0.0.1:{server.server_port}/auth/callback"
        if not open_browser(f"{ISSUER}{AUTHORIZE}?{urlencode(parameters)}"):
            raise AuthError("无法打开系统浏览器；请在可用桌面会话中重新登录。", code="browser_unavailable")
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
    def __init__(self, root: Path, *, request=None, clock=time.time):
        self.store = CredentialStore(root)
        self._request = request or _request
        self._clock = clock

    def _state(self) -> dict:
        state = self.store.read()
        if state is None:
            state = {"version": 1, "host_id": "urn:uuid:" + str(uuid.uuid4()), "registrations": {},
                     "active": None, "suspended": None, "auth_epoch": 0}
            self.store.write(state)
        if (not isinstance(state.get("registrations"), dict) or not isinstance(state.get("auth_epoch"), int)
                or isinstance(state["auth_epoch"], bool) or state["auth_epoch"] < 0
                or not isinstance(state.get("host_id"), str) or not state["host_id"].startswith("urn:uuid:")
                or state.get("suspended") not in (None, *SUSPENSIONS)):
            raise AuthError("SIWC 凭据状态无效，已停止使用。", code="storage_error")
        try:
            uuid.UUID(state["host_id"][9:])
            if state.get("active") is not None and state["active"] not in state["registrations"]:
                raise ValueError("registration")
            for client, record in state["registrations"].items():
                _registration(client)
                if (not isinstance(record, dict) or not isinstance(record.get("subject"), str)
                        or not record["subject"] or not isinstance(record.get("email"), str)
                        or not isinstance(record.get("scopes"), list)
                        or not all(isinstance(scope, str) for scope in record["scopes"])):
                    raise ValueError("record")
                if record.get("access_token"):
                    for key in ("access_token", "refresh_token", "id_token"):
                        _token(record[key])
                    expires = record.get("expires_at")
                    if isinstance(expires, bool) or not isinstance(expires, (int, float)) or not math.isfinite(expires):
                        raise ValueError("expiry")
        except (ValueError, KeyError, TypeError, AuthError):
            raise AuthError("SIWC 凭据状态无效，已停止使用。", code="storage_error") from None
        return state

    @staticmethod
    def _summary(state: dict) -> dict:
        record = state["registrations"].get(state.get("active"), {})
        return {"authenticated": bool(record.get("access_token")),
                "planAuthorized": PLAN_SCOPE in record.get("scopes", []),
                "suspended": bool(state.get("suspended")), "reason": state.get("suspended"),
                "email": record.get("email", ""), "subject": record.get("subject", ""),
                "registrationId": state.get("active"), "expiresAt": record.get("expires_at"),
                "authEpoch": state["auth_epoch"]}

    def status(self) -> dict:
        with self.store.lock():
            return self._summary(self._state())

    def check_active(self, registration_id: str, subject: str, authorization_epoch: int | None = None) -> None:
        """Recheck local authorization without refreshing tokens or making a network call."""
        with self.store.lock():
            state = self._state()
            current = self._summary(state)
            if state.get("suspended"):
                reason = state["suspended"]
                raise AuthError(STOP_MESSAGES.get(reason, STOP_MESSAGES["auth_required"]), code=reason)
            if (not current["authenticated"] or not current["planAuthorized"]
                    or current["registrationId"] != registration_id or current["subject"] != subject
                    or (authorization_epoch is not None and current["authEpoch"] != authorization_epoch)):
                raise AuthError("运行期间 SA 授权或账号已改变，已停止使用旧会话。", code="auth_changed")

    def _record(self, response: dict, client: str, *, nonce: str | None = None,
                previous: dict | None = None) -> dict:
        previous = previous or {}
        access = _token(response.get("access_token"))
        refresh = _token(response.get("refresh_token"))
        if response.get("token_type", "").lower() != "bearer":
            raise AuthError("OpenAI 未返回 Bearer 凭据。", code="invalid_response")
        expires = response.get("expires_in")
        if isinstance(expires, bool) or not isinstance(expires, (int, float)) or not 0 < expires <= 86400:
            raise AuthError("OpenAI 返回的凭据有效期无效。", code="invalid_response")
        scope = response.get("scope", " ".join(previous.get("scopes", [])))
        if not isinstance(scope, str):
            raise AuthError("OpenAI 返回的授权范围无效。", code="invalid_response")
        claims = None
        if response.get("id_token") is not None:
            id_token = _token(response["id_token"])
            claims = _validate_id(id_token, client, nonce=nonce, subject=previous.get("subject"),
                                  request=self._request)
        elif nonce is not None or not previous.get("subject"):
            raise AuthError("OpenAI 未返回可验证的账号身份。", code="invalid_identity")
        else:
            id_token = previous["id_token"]
        earliest = response.get("earliest_refresh_at", 0)
        if isinstance(earliest, bool) or not isinstance(earliest, (int, float)) or not math.isfinite(earliest):
            raise AuthError("OpenAI 返回的续期时间无效。", code="invalid_response")
        email = claims.get("email", "") if claims else previous.get("email", "")
        if not isinstance(email, str) or len(email) > 512 or any(ord(c) < 32 for c in email):
            email = ""
        return {"subject": claims["sub"] if claims else previous["subject"], "email": email,
                "access_token": access, "refresh_token": refresh, "id_token": id_token,
                "scopes": sorted(set(scope.split())), "expires_at": self._clock() + min(expires, 3600),
                "earliest_refresh_at": earliest, "refresh_pending": False}

    def login(self, open_browser=webbrowser.open, *, timeout: float = 300, new_account: bool = False) -> dict:
        if not 0 < timeout <= 600:
            raise ValueError("登录等待时间必须大于 0 且不超过 600 秒")
        with self.store.lock("login", timeout=1):
            with self.store.lock():
                state = self._state()
                epoch = state["auth_epoch"]
                client = None if new_account else state.get("active")
                previous = state["registrations"].get(client, {})
                host_id = state["host_id"]
            verifier = secrets.token_urlsafe(48)
            nonce = secrets.token_urlsafe(32)
            parameters = {"client_id": client or "dynamic_agent_client", "ext_agent_host_id": host_id,
                          "response_type": "code", "scope": SCOPES, "resource": RESOURCE,
                          "state": secrets.token_urlsafe(32), "nonce": nonce, "code_challenge_method": "S256",
                          "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()}
            if not client:
                parameters["agent_name_hint"] = APP_NAME
            elif previous.get("id_token"):
                parameters["id_token_hint"] = previous["id_token"]
            if client and PLAN_SCOPE not in previous.get("scopes", []):
                parameters["prompt"] = "consent"
            result = _wait_callback(parameters, open_browser=open_browser, timeout=timeout)
            issued = _registration(result.get("client_id", client))
            if client and issued != client:
                raise AuthError("返回的客户端注册与所选账号不一致，未更新凭据。", code="invalid_identity")
            with self.store.lock():
                state = self._state()
                if state["auth_epoch"] != epoch:
                    raise AuthError("等待登录期间授权状态已改变，请重新发起登录。", code="auth_changed")
                response = self._request("POST", TOKEN, {"grant_type": "authorization_code", "client_id": issued,
                    "code": _token(result["code"]), "code_verifier": verifier,
                    "redirect_uri": parameters["redirect_uri"], "resource": RESOURCE})
                record = self._record(response, issued, nonce=nonce, previous=previous)
                existing = state["registrations"].get(issued)
                if existing and existing.get("subject") != record["subject"]:
                    raise AuthError("账号与已有客户端注册不一致，未覆盖凭据。", code="invalid_identity")
                state["registrations"][issued] = record
                state.update(active=issued, suspended=None, auth_epoch=epoch + 1)
                self.store.write(state)
                return self._summary(state)

    def access(self) -> AccessGrant:
        with self.store.lock():
            state = self._state()
            reason = state.get("suspended")
            if reason:
                raise AuthError(STOP_MESSAGES.get(reason, STOP_MESSAGES["auth_required"]), code=reason)
            client = state.get("active")
            record = state["registrations"].get(client)
            if not record or not record.get("access_token"):
                raise AuthError("请先通过 SA 的 Sign in with ChatGPT 登录并授权订阅额度。")
            if PLAN_SCOPE not in record.get("scopes", []):
                raise AuthError("已登录，但未授权 SA 使用 ChatGPT 订阅额度。", code="plan_not_authorized")
            if record.get("refresh_pending"):
                state["suspended"] = "refresh_uncertain"
                self.store.write(state)
                raise AuthError(STOP_MESSAGES["refresh_uncertain"], code="refresh_uncertain")
            now = self._clock()
            if record["expires_at"] <= now + 60:
                if now < record.get("earliest_refresh_at", 0):
                    raise AuthError("尚未到 OpenAI 允许的续期时间，暂不启动新任务。", code="refresh_not_due")
                # Journal before sending: a crash after rotation must not replay the old token.
                record["refresh_pending"] = True
                self.store.write(state)
                try:
                    response = self._request("POST", TOKEN, {"grant_type": "refresh_token", "client_id": client,
                        "refresh_token": record["refresh_token"], "resource": RESOURCE})
                    replacement = self._record(response, client, previous=record)
                except AuthError as exc:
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
                    state["auth_epoch"] += 1
                    self.store.write(state)
                    raise AuthError(STOP_MESSAGES[reason], code=reason) from None
                state["registrations"][client] = record = replacement
                self.store.write(state)
                if PLAN_SCOPE not in record["scopes"]:
                    raise AuthError("OpenAI 续期结果已不包含订阅使用权限，已停止请求。", code="plan_not_authorized")
            return AccessGrant(record["access_token"], client, record["subject"], state["auth_epoch"])

    def suspend(self, reason: str) -> None:
        if reason not in SUSPENSIONS:
            reason = "auth_required"
        with self.store.lock():
            state = self._state()
            state["suspended"] = reason
            state["auth_epoch"] += 1
            self.store.write(state)

    def logout(self) -> dict:
        with self.store.lock():
            state = self._state()
            client = state.get("active")
            record = state["registrations"].get(client, {})
            refresh = record.get("refresh_token")
            # Fail closed locally even if remote revocation is interrupted.
            state["suspended"] = "auth_required"
            state["auth_epoch"] += 1
            self.store.write(state)
            confirmed = not bool(refresh)
            if refresh:
                try:
                    discovery = self._request("GET", DISCOVERY)
                    if discovery.get("issuer") != ISSUER or discovery.get("revocation_endpoint") != ISSUER + REVOKE:
                        raise AuthError("OpenAI 撤销入口校验失败。", code="invalid_endpoint")
                    self._request("POST", REVOKE, {"token": refresh, "token_type_hint": "refresh_token", "client_id": client})
                    confirmed = True
                except AuthError:
                    confirmed = False
            for key in ("access_token", "refresh_token", "id_token", "refresh_pending", "expires_at"):
                record.pop(key, None)
            self.store.write(state)
            return {**self._summary(state), "remoteRevocationConfirmed": confirmed,
                    "message": "已退出并撤销授权会话。" if confirmed else
                    "已在本机退出，但未确认远端撤销；请在 ChatGPT 设置中断开 SA。"}
