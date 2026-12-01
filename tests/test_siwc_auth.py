"""No real account, token, or provider request is used by these tests."""

import concurrent.futures
import ctypes
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from ctypes import wintypes
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from sa.auth import AccessGrant, AuthError, SiwcAuth
from sa.auth.client import (DISCOVERY, ISSUER, JWKS, PLAN_SCOPE, RESOURCE, REVOKE, SCOPES,
                            TOKEN, _HttpFailure, _request, _validate_id, _wait_callback)
from sa.auth.storage import CredentialStore


class FakeOpenAI:
    def __init__(self, key):
        self.key = key
        self.jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
        self.jwk.update(kid="test-key", alg="RS256", use="sig")
        self.client = "oaiapp_test"
        self.subject = "subject-test"
        self.nonce = ""
        self.scopes = SCOPES
        self.requests = []
        self.refreshes = 0
        self.error = None
        self.claim_override = {}

    def identity(self, *, nonce=True):
        claims = {"iss": ISSUER, "aud": self.client, "sub": self.subject, "email": "test@example.invalid",
                  "iat": int(time.time()) - 1, "exp": int(time.time()) + 3600}
        if nonce:
            claims["nonce"] = self.nonce
        claims.update(self.claim_override)
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": "test-key"})

    def __call__(self, method, path, fields=None):
        self.requests.append((method, path, fields))
        if path == JWKS:
            return {"keys": [self.jwk]}
        if path == DISCOVERY:
            return {"issuer": ISSUER, "revocation_endpoint": ISSUER + REVOKE}
        if self.error:
            raise self.error
        if path == REVOKE:
            return {}
        assert (method, path) == ("POST", TOKEN)
        refreshing = fields["grant_type"] == "refresh_token"
        if refreshing:
            self.refreshes += 1
        return {"access_token": f"synthetic-access-{self.refreshes}",
                "refresh_token": f"synthetic-refresh-{self.refreshes}", "id_token": self.identity(nonce=not refreshing),
                "token_type": "Bearer", "scope": self.scopes, "expires_in": 3600}


class SiwcTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "siwc"
        self.api = FakeOpenAI(self.key)
        self.now = time.time()
        self.auth = SiwcAuth(self.root, request=self.api, clock=lambda: self.now)

    def login(self, *, auth=None, callback_override=None):
        def callback(parameters, **_kwargs):
            self.parameters = dict(parameters)
            parameters["redirect_uri"] = "http://127.0.0.1:12345/auth/callback"
            self.api.nonce = parameters["nonce"]
            result = {"code": "synthetic-code", "state": parameters["state"], "client_id": self.api.client}
            result.update(callback_override or {})
            return result
        with patch("sa.auth.client._wait_callback", side_effect=callback):
            return (auth or self.auth).login()

    def test_login_uses_pkce_dynamic_registration_and_verified_identity(self):
        result = self.login()
        self.assertTrue(result["authenticated"])
        self.assertTrue(result["planAuthorized"])
        self.assertEqual(self.parameters["client_id"], "dynamic_agent_client")
        self.assertEqual(self.parameters["agent_name_hint"], "lazyhz-superagent")
        self.assertEqual(self.parameters["code_challenge_method"], "S256")
        token_request = next(fields for _, path, fields in self.api.requests if path == TOKEN)
        self.assertEqual(token_request["client_id"], "oaiapp_test")
        self.assertEqual(token_request["resource"], RESOURCE)
        self.assertNotIn("client_secret", token_request)
        self.assertNotIn("synthetic-access", json.dumps(result))
        self.assertNotIn("synthetic-refresh", json.dumps(result))
        grant = self.auth.access()
        self.assertIsInstance(grant, AccessGrant)
        self.assertEqual(grant.registration_id, "oaiapp_test")
        self.assertEqual(grant.subject, "subject-test")
        self.assertNotIn(grant.access_token, repr(grant))

    def test_returning_login_reuses_host_and_client(self):
        self.login()
        host = self.parameters["ext_agent_host_id"]
        second = SiwcAuth(self.root, request=self.api)
        self.login(auth=second)
        self.assertEqual(self.parameters["ext_agent_host_id"], host)
        self.assertEqual(self.parameters["client_id"], "oaiapp_test")
        self.assertNotIn("agent_name_hint", self.parameters)
        self.assertIn("id_token_hint", self.parameters)

    def test_missing_plan_scope_keeps_identity_but_denies_access(self):
        self.api.scopes = "openid profile email offline_access"
        result = self.login()
        self.assertTrue(result["authenticated"])
        self.assertFalse(result["planAuthorized"])
        with self.assertRaisesRegex(AuthError, "未授权"):
            self.auth.access()
        self.login()
        self.assertEqual(self.parameters["prompt"], "consent")

    def test_identity_errors_do_not_activate_or_overwrite_account(self):
        for override in ({"nonce": "wrong"}, {"aud": "other"}, {"iss": "https://attacker.invalid"},
                         {"exp": 1}, {"sub": ""}):
            with self.subTest(override=override):
                self.api.claim_override = override
                with self.assertRaises(AuthError):
                    self.login()
                self.assertFalse(self.auth.status()["authenticated"])
        self.api.claim_override = {}
        self.login()
        self.api.subject = "other-subject"
        with self.assertRaises(AuthError):
            self.login()
        self.assertEqual(self.auth.status()["subject"], "subject-test")
        self.assertEqual(self.auth.access().subject, "subject-test")

    def test_returning_registration_mismatch_does_not_exchange_code(self):
        self.login()
        before = len(self.api.requests)
        with self.assertRaises(AuthError):
            self.login(callback_override={"client_id": "oaiapp_other"})
        self.assertEqual(len(self.api.requests), before)

    def test_logout_while_browser_is_open_invalidates_pending_login_before_exchange(self):
        self.login()
        def callback(parameters, **_kwargs):
            self.auth.logout()
            self.api.requests.clear()
            parameters["redirect_uri"] = "http://127.0.0.1:12345/auth/callback"
            return {"code": "synthetic-code", "client_id": self.api.client}
        with patch("sa.auth.client._wait_callback", side_effect=callback):
            with self.assertRaises(AuthError) as caught:
                self.auth.login()
        self.assertEqual(caught.exception.code, "auth_changed")
        self.assertEqual(self.api.requests, [])
        self.assertFalse(self.auth.status()["authenticated"])

    def test_active_check_stops_previous_epoch_even_after_same_account_relogin(self):
        self.login()
        grant = self.auth.access()
        self.auth.check_active(grant.registration_id, grant.subject, grant.authorization_epoch)
        self.login()
        self.assertGreater(self.auth.status()["authEpoch"], grant.authorization_epoch)
        before = len(self.api.requests)
        with self.assertRaises(AuthError):
            self.auth.check_active(grant.registration_id, grant.subject, grant.authorization_epoch)
        self.assertEqual(len(self.api.requests), before)

    def test_unsigned_and_token_supplied_external_key_are_never_accepted(self):
        token = jwt.encode({"sub": "attacker"}, key="", algorithm="none", headers={"kid": "test-key"})
        with self.assertRaises(AuthError):
            _validate_id(token, self.api.client, request=self.api)
        self.assertEqual(self.api.requests, [])
        untrusted_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        claims = {"sub": "attacker", "iss": ISSUER, "aud": self.api.client,
                  "exp": int(time.time()) + 3600, "iat": int(time.time()) - 1}
        token = jwt.encode(claims, untrusted_key, algorithm="RS256",
                           headers={"kid": "test-key", "jku": "https://attacker.invalid/keys"})
        with self.assertRaises(AuthError):
            _validate_id(token, self.api.client, request=self.api)
        self.assertEqual([path for _, path, _ in self.api.requests], [JWKS])

    def test_parallel_workers_refresh_once_and_replace_rotation_atomically(self):
        self.login()
        self.now += 3550
        second = SiwcAuth(self.root, request=self.api, clock=lambda: self.now)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            grants = list(pool.map(lambda n: (self.auth if n % 2 else second).access(), range(8)))
        self.assertEqual(self.api.refreshes, 1)
        self.assertEqual({grant.access_token for grant in grants}, {"synthetic-access-1"})
        self.now += 3550
        self.auth.access()
        refreshes = [fields for _, path, fields in self.api.requests if path == TOKEN and fields["grant_type"] == "refresh_token"]
        self.assertEqual([fields["refresh_token"] for fields in refreshes], ["synthetic-refresh-0", "synthetic-refresh-1"])
        self.assertTrue(all("scope" not in fields for fields in refreshes))

    def test_refresh_keeps_authorization_epoch_and_honors_earliest_refresh(self):
        self.login()
        grant = self.auth.access()
        self.now += 3550
        with self.auth.store.lock():
            state = self.auth.store.read()
            state["registrations"]["oaiapp_test"]["earliest_refresh_at"] = self.now + 10
            self.auth.store.write(state)
        with self.assertRaises(AuthError) as caught:
            self.auth.access()
        self.assertEqual(caught.exception.code, "refresh_not_due")
        self.assertEqual(self.api.refreshes, 0)
        self.now += 10
        self.auth.access()
        self.assertEqual(self.auth.status()["authEpoch"], grant.authorization_epoch)
        self.auth.check_active(grant.registration_id, grant.subject, grant.authorization_epoch)

    def test_refresh_network_uncertainty_persists_pause_without_retry(self):
        self.login()
        self.now += 3550
        self.api.error = AuthError("synthetic failure", code="network_error")
        with self.assertRaisesRegex(AuthError, "续期结果"):
            self.auth.access()
        before = len(self.api.requests)
        self.api.error = None
        with self.assertRaises(AuthError):
            SiwcAuth(self.root, request=self.api).access()
        self.assertEqual(len(self.api.requests), before)
        with self.auth.store.lock():
            self.assertIn("refresh_token", self.auth.store.read()["registrations"]["oaiapp_test"])

    def test_terminal_refresh_clears_tokens_but_keeps_registration(self):
        self.login()
        self.now += 3550
        self.api.error = _HttpFailure(400, "refresh_token_reused")
        with self.assertRaises(AuthError):
            self.auth.access()
        state = self.auth.status()
        self.assertFalse(state["authenticated"])
        self.assertEqual(state["registrationId"], "oaiapp_test")
        self.assertEqual(state["reason"], "auth_required")

    def test_refresh_loss_after_rotation_requires_login_instead_of_token_replay(self):
        self.login()
        self.now += 3550
        original_write = self.auth.store.write
        def fail_replacement(state):
            record = state["registrations"].get("oaiapp_test", {})
            if record.get("access_token") == "synthetic-access-1":
                raise AuthError("synthetic write failure", code="storage_error")
            original_write(state)
        with patch.object(self.auth.store, "write", side_effect=fail_replacement):
            with self.assertRaises(AuthError):
                self.auth.access()
        self.assertEqual(self.api.refreshes, 1)
        with self.assertRaisesRegex(AuthError, "续期结果"):
            self.auth.access()
        self.assertEqual(self.api.refreshes, 1)

    def test_refresh_permission_removal_stops_new_inference(self):
        self.login()
        self.now += 3550
        self.api.scopes = "openid email"
        with self.assertRaisesRegex(AuthError, "订阅使用权限"):
            self.auth.access()
        with self.assertRaisesRegex(AuthError, "未授权"):
            self.auth.access()
        self.assertEqual(self.api.refreshes, 1)

    def test_suspension_survives_restart_and_does_not_contact_provider(self):
        self.login()
        for reason in ("auth_required", "access_denied", "rate_limited"):
            self.auth.suspend(reason)
            before = len(self.api.requests)
            with self.assertRaises(AuthError) as caught:
                SiwcAuth(self.root, request=self.api).access()
            self.assertEqual(caught.exception.code, reason)
            self.assertEqual(len(self.api.requests), before)

    def test_logout_revokes_and_erases_tokens_preserving_registration(self):
        self.login()
        result = self.auth.logout()
        self.assertTrue(result["remoteRevocationConfirmed"])
        self.assertFalse(result["authenticated"])
        with self.assertRaises(AuthError):
            self.auth.access()
        with self.auth.store.lock():
            record = self.auth.store.read()["registrations"]["oaiapp_test"]
        self.assertNotIn("access_token", record)
        self.assertNotIn("refresh_token", record)
        self.assertNotIn("id_token", record)
        self.assertTrue(any(path == REVOKE for _, path, _ in self.api.requests))

    def test_logout_network_error_stops_locally_and_reports_remote_uncertainty(self):
        self.login()
        self.api.error = AuthError("synthetic network error", code="network_error")
        result = self.auth.logout()
        self.assertFalse(result["remoteRevocationConfirmed"])
        self.assertFalse(result["authenticated"])
        self.assertIn("未确认远端撤销", result["message"])

    def test_logout_rejects_discovery_redirect_to_non_official_host(self):
        self.login()
        original = self.api
        def request(method, path, fields=None):
            if path == DISCOVERY:
                return {"issuer": ISSUER, "revocation_endpoint": "https://attacker.invalid/revoke"}
            return original(method, path, fields)
        self.auth._request = request
        self.assertFalse(self.auth.logout()["remoteRevocationConfirmed"])
        self.assertFalse(any(path == REVOKE for _, path, _ in self.api.requests))

    def test_storage_is_encrypted_on_windows_and_permissions_are_private(self):
        self.login()
        raw = self.auth.store.path.read_bytes()
        if os.name == "nt":
            self.assertNotIn(b"synthetic-access", raw)
            self.assertNotIn(b"synthetic-refresh", raw)
        else:
            self.assertEqual(self.auth.store.path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)

    @unittest.skipUnless(os.name == "nt", "Windows ACL verification")
    def test_windows_credentials_have_protected_single_principal_acl(self):
        self.login()
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi.GetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p,
                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        advapi.GetFileSecurityW.restype = wintypes.BOOL
        advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
        advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        for path in (self.root, self.auth.store.path, self.root / "credentials.lock"):
            required = wintypes.DWORD()
            advapi.GetFileSecurityW(str(path), 5, None, 0, ctypes.byref(required))
            buffer = ctypes.create_string_buffer(required.value)
            self.assertTrue(advapi.GetFileSecurityW(str(path), 5, buffer, required, ctypes.byref(required)))
            output = ctypes.c_void_p()
            self.assertTrue(advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(buffer, 1, 5, ctypes.byref(output), None))
            try:
                sddl = ctypes.wstring_at(output)
                self.assertTrue(sddl.startswith("O:"))
                self.assertIn("D:P", sddl)
                owner = sddl[2:sddl.index("D:P")]
                self.assertTrue(sddl.endswith(f";;;{owner})"))
                self.assertEqual(sddl.count("("), 1)
                self.assertIn("(A;", sddl)
                self.assertNotIn(";;;WD)", sddl)
                self.assertNotIn(";;;BU)", sddl)
                self.assertNotIn(";;;AU)", sddl)
            finally:
                free(output)

    def test_corrupt_store_and_hardlinked_credentials_fail_closed(self):
        self.login()
        original = self.auth.store.path.read_bytes()
        self.auth.store.path.write_bytes(b"corrupt")
        with self.assertRaises(AuthError) as caught:
            self.auth.access()
        self.assertEqual(caught.exception.code, "storage_error")
        self.auth.store.path.write_bytes(original)
        alias = Path(self.temp.name) / "credentials-alias"
        os.link(self.auth.store.path, alias)
        with self.assertRaisesRegex(AuthError, "硬链接"):
            self.auth.access()
        alias.unlink()

    def test_cross_process_lock_prevents_concurrent_refresh_storage_access(self):
        self.auth.status()
        child = "from sa.auth.storage import CredentialStore; from pathlib import Path; import sys; from sa.auth import AuthError\ntry:\n with CredentialStore(Path(sys.argv[1])).lock(timeout=0.1): print('unexpected')\nexcept AuthError as e: print(e.code)"
        with self.auth.store.lock():
            result = subprocess.run([sys.executable, "-c", child, str(self.root)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "auth_busy")


class CallbackTests(unittest.TestCase):
    def browser(self, mutate=None):
        self.statuses = []
        self.thread_error = None
        def open_browser(url):
            params = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
            callback = urlsplit(params["redirect_uri"])
            query = {"code": "synthetic-code", "state": params["state"], "client_id": "oaiapp_test"}
            variants = mutate(query) if mutate else [query]
            def request():
                try:
                    for variant in variants:
                        conn = http.client.HTTPConnection(callback.hostname, callback.port, timeout=2)
                        conn.request("GET", callback.path + "?" + urlencode(variant, doseq=True))
                        response = conn.getresponse()
                        self.statuses.append(response.status)
                        self.assertEqual(response.getheader("Cache-Control"), "no-store")
                        body = response.read()
                        self.assertNotIn(b"synthetic-code", body)
                        conn.close()
                except BaseException as exc:
                    self.thread_error = exc
            self.thread = threading.Thread(target=request)
            self.thread.start()
            return True
        return open_browser

    def test_invalid_state_and_duplicate_fields_cannot_consume_valid_attempt(self):
        browser = self.browser(lambda query: [{**query, "state": "incorrect"},
                                               {**query, "code": ["one", "two"]}, query])
        parameters = {"state": "test-state"}
        result = _wait_callback(parameters, open_browser=browser, timeout=3)
        self.thread.join(3)
        self.assertIsNone(self.thread_error)
        self.assertEqual(self.statuses, [400, 400, 200])
        self.assertEqual(result["code"], "synthetic-code")
        self.assertTrue(parameters["redirect_uri"].startswith("http://127.0.0.1:"))

    def test_declined_consent_is_not_exchanged(self):
        with self.assertRaises(AuthError) as caught:
            _wait_callback({"state": "test"}, open_browser=self.browser(
                lambda query: [{"state": query["state"], "error": "access_denied"}]), timeout=3)
        self.thread.join(3)
        self.assertIsNone(self.thread_error)
        self.assertEqual(caught.exception.code, "consent_denied")

    def test_timeout_and_no_browser_are_bounded(self):
        with self.assertRaises(AuthError) as caught:
            _wait_callback({"state": "test"}, open_browser=lambda _: True, timeout=0.01)
        self.assertEqual(caught.exception.code, "login_timeout")
        with self.assertRaises(AuthError) as caught:
            _wait_callback({"state": "test"}, open_browser=lambda _: False, timeout=1)
        self.assertEqual(caught.exception.code, "browser_unavailable")


class TransportTests(unittest.TestCase):
    @patch("sa.auth.client.http.client.HTTPSConnection")
    def test_fixed_endpoint_no_redirect_and_redacted_provider_errors(self, connect):
        for path in ("https://attacker.invalid/", "/unknown"):
            with self.assertRaises(AuthError):
                _request("POST", path, {"token": "synthetic-secret"})
        connect.assert_not_called()
        response = connect.return_value.getresponse.return_value
        response.status = 302
        response.read.return_value = b'{"error":"synthetic-secret"}'
        with self.assertRaises(AuthError) as caught:
            _request("POST", TOKEN, {"token": "synthetic-secret"})
        self.assertNotIn("synthetic-secret", str(caught.exception))
        self.assertEqual(connect.call_args.args[0], "auth.openai.com")
        self.assertEqual(connect.return_value.request.call_count, 1)


if __name__ == "__main__":
    unittest.main()
