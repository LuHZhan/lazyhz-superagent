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
from ctypes import wintypes
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from sa.auth import AccessGrant, AuthError, SiwcAuth
from sa.auth.client import (
    DISCOVERY,
    ISSUER,
    JWKS,
    RESOURCE,
    REVOKE,
    SCOPES,
    TOKEN,
    _HttpFailure,
    _request,
    _validate_id,
    _wait_callback,
)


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
        self.response_override = {}
        self.omitted_fields = set()

    def identity(self, *, nonce=True):
        claims = {
            "iss": ISSUER,
            "aud": self.client,
            "sub": self.subject,
            "email": "test@example.invalid",
            "iat": int(time.time()) - 1,
            "exp": int(time.time()) + 3600,
        }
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
        result = {
            "access_token": f"synthetic-access-{self.refreshes}",
            "refresh_token": f"synthetic-refresh-{self.refreshes}",
            "id_token": self.identity(nonce=not refreshing),
            "token_type": "Bearer",
            "scope": self.scopes,
            "expires_in": 3600,
        }
        result.update(self.response_override)
        return {key: value for key, value in result.items() if key not in self.omitted_fields}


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

    def login(self, *, auth=None, callback_override=None, new_account=False):
        def callback(parameters, **_kwargs):
            self.parameters = dict(parameters)
            parameters["redirect_uri"] = "http://127.0.0.1:12345/auth/callback"
            self.api.nonce = parameters["nonce"]
            result = {"code": "synthetic-code", "state": parameters["state"], "client_id": self.api.client}
            result.update(callback_override or {})
            return result

        with patch("sa.auth.client._wait_callback", side_effect=callback):
            return (auth or self.auth).login(new_account=new_account)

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

    def test_failed_initial_exchange_or_identity_keeps_only_pending_registration(self):
        for kind in ("exchange", "identity"):
            with self.subTest(kind=kind):
                auth = SiwcAuth(self.root / kind, request=self.api, clock=lambda: self.now)
                self.api.error = _HttpFailure(400, "invalid_grant") if kind == "exchange" else None
                self.api.claim_override = {"aud": "unverified-private-identity"} if kind == "identity" else {}
                with self.assertRaises(AuthError):
                    self.login(auth=auth)
                initial = self.parameters
                self.assertEqual(initial["client_id"], "dynamic_agent_client")
                with auth.store.lock():
                    state = auth.store.read()
                self.assertEqual(
                    state["pending_registration"],
                    {"client_id": self.api.client, "host_id": initial["ext_agent_host_id"]},
                )
                self.assertEqual(state["registrations"], {})
                self.assertIsNone(state["active"])
                self.assertEqual(state["auth_epoch"], 0)
                self.assertNotIn("synthetic-", json.dumps(state))
                self.assertNotIn("unverified-private-identity", json.dumps(state))
                self.assertFalse(auth.status()["authenticated"])
                before = len(self.api.requests)
                with self.assertRaises(AuthError):
                    auth.access()
                self.assertEqual(len(self.api.requests), before)
                self.api.error = None
                self.api.claim_override = {}
                reopened = SiwcAuth(auth.store.root, request=self.api, clock=lambda: self.now)
                result = self.login(auth=reopened)
                self.assertEqual(self.parameters["client_id"], self.api.client)
                self.assertEqual(self.parameters["ext_agent_host_id"], initial["ext_agent_host_id"])
                self.assertNotEqual(self.parameters["state"], initial["state"])
                self.assertNotEqual(self.parameters["nonce"], initial["nonce"])
                self.assertNotEqual(self.parameters["code_challenge"], initial["code_challenge"])
                self.assertNotIn("agent_name_hint", self.parameters)
                self.assertNotIn("id_token_hint", self.parameters)
                self.assertNotIn("prompt", self.parameters)
                self.assertTrue(result["authenticated"])
                with reopened.store.lock():
                    self.assertNotIn("pending_registration", reopened.store.read())

    def test_pending_client_cannot_be_changed_by_returning_callback(self):
        self.api.error = _HttpFailure(400, "invalid_grant")
        with self.assertRaises(AuthError):
            self.login()
        before = len(self.api.requests)
        with self.assertRaises(AuthError):
            self.login(callback_override={"client_id": "oaiapp_other"})
        self.assertEqual(len(self.api.requests), before)
        with self.auth.store.lock():
            self.assertEqual(self.auth.store.read()["pending_registration"]["client_id"], self.api.client)

    def test_only_explicit_new_account_skips_pending_registration(self):
        self.api.error = _HttpFailure(400, "invalid_grant")
        with self.assertRaises(AuthError):
            self.login()
        self.api.client = "oaiapp_second"
        self.api.subject = "second-subject"
        self.api.error = None
        result = self.login(new_account=True)
        self.assertEqual(self.parameters["client_id"], "dynamic_agent_client")
        self.assertEqual(result["registrationId"], "oaiapp_second")
        self.assertEqual(result["subject"], "second-subject")

    def test_failed_new_account_keeps_existing_account_and_default_selection(self):
        self.login()
        original_client, original_subject = self.api.client, self.api.subject
        with self.auth.store.lock():
            before = self.auth.store.read()
        self.api.client, self.api.subject = "oaiapp_second", "second-subject"
        self.api.claim_override = {"aud": "wrong"}
        with self.assertRaises(AuthError):
            self.login(new_account=True)
        with self.auth.store.lock():
            failed = self.auth.store.read()
        self.assertEqual(failed["active"], before["active"])
        self.assertEqual(failed["auth_epoch"], before["auth_epoch"])
        self.assertEqual(failed["registrations"], before["registrations"])
        self.assertEqual(failed["pending_registration"]["client_id"], "oaiapp_second")
        self.api.client, self.api.subject = original_client, original_subject
        self.api.claim_override = {}
        result = self.login()
        self.assertEqual(self.parameters["client_id"], original_client)
        self.assertEqual(result["subject"], original_subject)

    def test_pending_registration_rejects_other_host_or_extra_sensitive_fields(self):
        self.auth.status()
        with self.auth.store.lock():
            initial = self.auth.store.read()
        for pending in (
            {"client_id": self.api.client, "host_id": "other-host"},
            {"client_id": self.api.client, "host_id": initial["host_id"], "id_token": "private"},
            {"client_id": "dynamic_agent_client", "host_id": initial["host_id"]},
        ):
            with self.subTest(pending=pending), self.auth.store.lock():
                self.auth.store.write({**initial, "pending_registration": pending})
                with self.assertRaises(AuthError) as caught:
                    self.auth._state()
                self.assertEqual(caught.exception.code, "storage_error")

    def test_callback_failure_and_changed_epoch_do_not_save_pending_registration(self):
        with (
            patch("sa.auth.client._wait_callback", side_effect=AuthError("declined", code="consent_denied")),
            self.assertRaises(AuthError),
        ):
            self.auth.login()
        with self.auth.store.lock():
            self.assertNotIn("pending_registration", self.auth.store.read())

        def callback(parameters, **_kwargs):
            self.auth.suspend("auth_required")
            return {"code": "synthetic-code", "client_id": self.api.client}

        with patch("sa.auth.client._wait_callback", side_effect=callback), self.assertRaises(AuthError) as caught:
            self.auth.login()
        self.assertEqual(caught.exception.code, "auth_changed")
        self.assertEqual(self.api.requests, [])
        with self.auth.store.lock():
            self.assertNotIn("pending_registration", self.auth.store.read())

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
        for override in (
            {"nonce": "wrong"},
            {"aud": "other"},
            {"iss": "https://attacker.invalid"},
            {"exp": 1},
            {"sub": ""},
        ):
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

    def test_identity_failure_categories_never_include_claim_values(self):
        sensitive = "do-not-print-private-claim"
        for override, category in (
            ({"nonce": sensitive}, "nonce"),
            ({"aud": sensitive}, "audience"),
            ({"aud": [sensitive]}, "audience"),
            ({"iss": sensitive}, "issuer"),
            ({"exp": 1}, "expired"),
            ({"iat": int(time.time()) + 3600}, "not_yet_valid"),
            ({"iat": sensitive}, "issued_at"),
            ({"sub": ""}, "subject"),
        ):
            with self.subTest(category=category, override=override):
                self.api.claim_override = override
                with self.assertRaises(AuthError) as caught:
                    self.login()
                self.assertEqual(caught.exception.code, "invalid_identity")
                self.assertEqual(caught.exception.diagnostic, {"stage": "id_token", "reason": category})
                self.assertIn(f"[{category}]", str(caught.exception))
                self.assertNotIn(sensitive, str(caught.exception))
                self.assertNotIn("synthetic-", str(caught.exception))
                self.assertFalse(self.auth.status()["authenticated"])

    def test_standard_audience_forms_still_bind_the_registered_client(self):
        for audience, extra in (
            (self.api.client, {}),
            ([self.api.client], {}),
            ([self.api.client, "another-resource"], {"azp": self.api.client}),
        ):
            with self.subTest(audience=audience):
                self.api.claim_override = {"aud": audience, **extra}
                result = self.login()
                self.assertTrue(result["authenticated"])
                self.assertEqual(result["registrationId"], self.api.client)

    def test_small_signed_iat_and_nbf_clock_skew_is_accepted(self):
        for fields in (("iat",), ("nbf",), ("iat", "nbf")):
            with self.subTest(fields=fields):
                self.api.claim_override = {field: int(time.time()) + 10 for field in fields}
                claims = _validate_id(self.api.identity(), self.api.client, request=self.api)
                self.assertEqual(claims["sub"], self.api.subject)

    def test_signed_iat_and_nbf_outside_clock_tolerance_are_rejected(self):
        for field in ("iat", "nbf"):
            with self.subTest(field=field):
                self.api.claim_override = {field: int(time.time()) + 90}
                with self.assertRaisesRegex(AuthError, r"\[not_yet_valid\]"):
                    _validate_id(self.api.identity(), self.api.client, request=self.api)

    def test_clock_tolerance_does_not_accept_recently_expired_identity(self):
        self.api.claim_override = {"iat": int(time.time()) - 60, "exp": int(time.time()) - 1}
        with self.assertRaisesRegex(AuthError, r"\[expired\]"):
            _validate_id(self.api.identity(), self.api.client, request=self.api)

    def test_clock_tolerance_does_not_bypass_audience_or_signature(self):
        self.api.claim_override = {"iat": int(time.time()) + 10, "aud": "other-client"}
        with self.assertRaisesRegex(AuthError, r"\[audience\]"):
            _validate_id(self.api.identity(), self.api.client, request=self.api)
        another = FakeOpenAI(rsa.generate_private_key(public_exponent=65537, key_size=2048))
        another.claim_override = {"iat": int(time.time()) + 10}
        with self.assertRaisesRegex(AuthError, r"\[signature\]"):
            _validate_id(another.identity(), self.api.client, request=self.api)

    def test_refresh_with_small_time_skew_rotates_once_and_preserves_epoch(self):
        self.login()
        before = self.auth.access()
        self.now += 3550
        self.api.claim_override = {"iat": int(time.time()) + 10, "nbf": int(time.time()) + 10}
        after = self.auth.access()
        self.assertEqual(self.api.refreshes, 1)
        self.assertEqual(after.access_token, "synthetic-access-1")
        self.assertEqual(after.authorization_epoch, before.authorization_epoch)
        self.assertFalse(self.auth.status()["suspended"])

    def test_multiple_audiences_and_azp_cannot_change_the_registered_client(self):
        for override, category in (
            ({"aud": [self.api.client, "other"]}, "authorized_party"),
            ({"aud": [self.api.client, "other"], "azp": "other"}, "authorized_party"),
            ({"aud": self.api.client, "azp": "other"}, "authorized_party"),
            ({"aud": [self.api.client], "azp": None}, "authorized_party"),
            ({"aud": ["other"], "azp": self.api.client}, "audience"),
            ({"aud": [self.api.client, 123], "azp": self.api.client}, "audience"),
        ):
            with self.subTest(override=override):
                self.api.claim_override = override
                with self.assertRaisesRegex(AuthError, rf"\[{category}\]"):
                    self.login()
                self.assertFalse(self.auth.status()["authenticated"])

    def test_identity_header_key_and_signature_failures_are_distinct(self):
        token = jwt.encode({"sub": "private-subject"}, key="", algorithm="none", headers={"kid": "test-key"})
        with self.assertRaisesRegex(AuthError, r"\[signing_header\]"):
            _validate_id(token, self.api.client, request=self.api)
        with self.assertRaisesRegex(AuthError, r"\[signing_key_match\]"):
            _validate_id(self.api.identity(), self.api.client, request=lambda *_: {"keys": [{}]})
        another = FakeOpenAI(rsa.generate_private_key(public_exponent=65537, key_size=2048))
        with self.assertRaisesRegex(AuthError, r"\[signature\]"):
            _validate_id(another.identity(), self.api.client, request=self.api)
        self.assertFalse(self.auth.status()["authenticated"])

    def test_logout_while_browser_is_open_invalidates_pending_login_before_exchange(self):
        self.login()

        def callback(parameters, **_kwargs):
            self.auth.logout()
            self.api.requests.clear()
            parameters["redirect_uri"] = "http://127.0.0.1:12345/auth/callback"
            return {"code": "synthetic-code", "client_id": self.api.client}

        with patch("sa.auth.client._wait_callback", side_effect=callback), self.assertRaises(AuthError) as caught:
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
        claims = {
            "sub": "attacker",
            "iss": ISSUER,
            "aud": self.api.client,
            "exp": int(time.time()) + 3600,
            "iat": int(time.time()) - 1,
        }
        token = jwt.encode(
            claims,
            untrusted_key,
            algorithm="RS256",
            headers={"kid": "test-key", "jku": "https://attacker.invalid/keys"},
        )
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
        refreshes = [
            fields for _, path, fields in self.api.requests if path == TOKEN and fields["grant_type"] == "refresh_token"
        ]
        self.assertEqual(
            [fields["refresh_token"] for fields in refreshes], ["synthetic-refresh-0", "synthetic-refresh-1"]
        )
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

    def test_refresh_field_diagnostics_survive_restart_without_replaying_tokens(self):
        private = "private-response-value-do-not-log"
        for field, value in (
            ("access_token", None),
            ("refresh_token", None),
            ("id_token", ""),
            ("token_type", None),
            ("token_type", 123),
            ("token_type", private),
            ("expires_in", private),
            ("expires_in", True),
            ("expires_in", float("nan")),
            ("scope", {"private": private}),
            ("earliest_refresh_at", private),
            ("earliest_refresh_at", float("inf")),
        ):
            with self.subTest(field=field, value=value):
                self.api.response_override = {}
                self.login()
                self.now += 3550
                self.api.response_override = {field: value}
                before = self.api.refreshes
                expected = {"stage": "token_response", "reason": field}
                with self.assertRaises(AuthError) as caught:
                    self.auth.access()
                self.assertEqual(caught.exception.code, "invalid_response")
                self.assertEqual(caught.exception.diagnostic, expected)
                reopened = SiwcAuth(self.root, request=self.api, clock=lambda: self.now)
                status = reopened.status()
                self.assertEqual(status["diagnostic"], expected)
                self.assertEqual(status["reason"], "invalid_response")
                requests = len(self.api.requests)
                with self.assertRaises(AuthError) as repeated:
                    reopened.access()
                with self.assertRaises(AuthError) as active:
                    reopened.check_active(self.api.client, self.api.subject)
                self.assertEqual(repeated.exception.diagnostic, expected)
                self.assertEqual(active.exception.diagnostic, expected)
                self.assertEqual(self.api.refreshes, before + 1)
                self.assertEqual(len(self.api.requests), requests)
                text = json.dumps(status) + str(caught.exception) + str(repeated.exception)
                self.assertNotIn(private, text)
                self.assertNotIn("synthetic-", text)
                with self.auth.store.lock():
                    state = self.auth.store.read()
                self.assertEqual(state["suspension_diagnostic"], expected)
                self.assertNotIn(private, json.dumps(state))
                self.assertTrue(state["registrations"][self.api.client]["refresh_pending"])

    def test_refresh_identity_reason_remains_distinct_from_response_fields(self):
        self.login()
        self.now += 3550
        self.api.claim_override = {"aud": "private-invalid-audience"}
        with self.assertRaises(AuthError) as caught:
            self.auth.access()
        expected = {"stage": "id_token", "reason": "audience"}
        self.assertEqual(caught.exception.diagnostic, expected)
        self.assertEqual(self.auth.status()["diagnostic"], expected)
        self.assertNotIn("private-invalid-audience", str(caught.exception))
        self.api.claim_override = {}
        result = self.login()
        self.assertIsNone(result["diagnostic"])
        with self.auth.store.lock():
            self.assertNotIn("suspension_diagnostic", self.auth.store.read())

    def test_refresh_without_id_token_keeps_verified_identity_and_rotates_credentials(self):
        self.login()
        original = self.auth.access()
        self.now += 3550
        self.api.omitted_fields = {"id_token"}
        grant = self.auth.access()
        self.assertEqual(grant.subject, original.subject)
        self.assertEqual(grant.authorization_epoch, original.authorization_epoch)
        self.assertEqual(grant.access_token, "synthetic-access-1")
        with self.auth.store.lock():
            record = self.auth.store.read()["registrations"][self.api.client]
        self.assertEqual(record["refresh_token"], "synthetic-refresh-1")
        self.assertFalse(record["refresh_pending"])

    def test_refresh_missing_replacement_is_rejected_and_old_refresh_not_reused(self):
        self.login()
        self.now += 3550
        self.api.omitted_fields = {"refresh_token"}
        with self.assertRaises(AuthError) as caught:
            self.auth.access()
        self.assertEqual(caught.exception.diagnostic, {"stage": "token_response", "reason": "refresh_token"})
        with self.assertRaises(AuthError):
            self.auth.access()
        self.assertEqual(self.api.refreshes, 1)
        self.assertEqual(self.auth.status()["reason"], "invalid_response")

    def test_response_object_and_first_login_identity_have_safe_diagnostics(self):
        with self.assertRaises(AuthError) as caught:
            self.auth._record(["private-provider-content"], self.api.client)
        self.assertEqual(caught.exception.diagnostic, {"stage": "token_response", "reason": "json_object"})
        self.assertNotIn("private-provider-content", str(caught.exception))
        self.api.omitted_fields = {"id_token"}
        with self.assertRaises(AuthError) as caught:
            self.login()
        self.assertEqual(caught.exception.code, "invalid_identity")
        self.assertEqual(caught.exception.diagnostic, {"stage": "token_response", "reason": "identity_missing"})
        self.assertFalse(self.auth.status()["authenticated"])

    def test_unknown_or_extended_diagnostics_do_not_escape_state_or_errors(self):
        self.login()
        for diagnostic in (
            None,
            {"stage": "private-stage", "reason": "scope"},
            {"stage": "token_response", "reason": "private-response"},
            {"stage": "token_response", "reason": "scope", "body": "private-body"},
            {"stage": [], "reason": "scope"},
        ):
            with self.subTest(diagnostic=diagnostic):
                self.assertIsNone(AuthError("safe", diagnostic=diagnostic).diagnostic)
                with self.auth.store.lock():
                    state = self.auth.store.read()
                    state["suspended"] = "invalid_response"
                    state.pop("suspension_diagnostic", None)
                    if diagnostic is not None:
                        state["suspension_diagnostic"] = diagnostic
                    self.auth.store.write(state)
                reopened = SiwcAuth(self.root, request=self.api)
                self.assertIsNone(reopened.status()["diagnostic"])
                before = len(self.api.requests)
                with self.assertRaises(AuthError) as caught:
                    reopened.access()
                self.assertIsNone(caught.exception.diagnostic)
                self.assertNotIn("private-", str(caught.exception))
                self.assertEqual(len(self.api.requests), before)

    def test_new_pause_and_logout_clear_old_diagnostics(self):
        for action in (lambda: self.auth.suspend("rate_limited"), self.auth.logout):
            self.api.response_override = {}
            self.login()
            self.now += 3550
            self.api.response_override = {"scope": None}
            with self.assertRaises(AuthError):
                self.auth.access()
            self.assertIsNotNone(self.auth.status()["diagnostic"])
            action()
            self.assertIsNone(self.auth.status()["diagnostic"])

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

        with patch.object(self.auth.store, "write", side_effect=fail_replacement), self.assertRaises(AuthError):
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

    def test_rate_limit_resume_changes_only_local_pause_and_epoch(self):
        self.login()
        self.auth.suspend("rate_limited")
        with self.auth.store.lock():
            before = self.auth.store.read()
            before["suspension_diagnostic"] = {"stage": "token_response", "reason": "scope"}
            self.auth.store.write(before)
        requests = len(self.api.requests)
        self.now += 7200  # 过期也不能在“解除本地暂停”里偷偷刷新。
        result = self.auth.resume_after_rate_limit(before["auth_epoch"])
        self.assertFalse(result["suspended"])
        self.assertIsNone(result["diagnostic"])
        self.assertEqual(result["authEpoch"], before["auth_epoch"] + 1)
        with self.auth.store.lock():
            after = self.auth.store.read()
        self.assertEqual(after["registrations"], before["registrations"])
        self.assertEqual(after["active"], before["active"])
        self.assertEqual(after["host_id"], before["host_id"])
        self.assertNotIn("suspension_diagnostic", after)
        self.assertEqual(len(self.api.requests), requests)
        with self.assertRaises(AuthError) as caught:
            self.auth.resume_after_rate_limit(before["auth_epoch"])
        self.assertEqual(caught.exception.code, "auth_changed")

    def test_rate_limit_resume_rejects_other_pause_reasons_without_mutation(self):
        self.login()
        for reason in (
            None,
            "auth_required",
            "access_denied",
            "refresh_uncertain",
            "invalid_client",
            "invalid_response",
        ):
            with self.subTest(reason=reason):
                if reason is not None:
                    self.auth.suspend(reason)
                with self.auth.store.lock():
                    before = self.auth.store.read()
                requests = len(self.api.requests)
                with self.assertRaises(AuthError) as caught:
                    self.auth.resume_after_rate_limit(before["auth_epoch"])
                self.assertEqual(caught.exception.code, "resume_not_allowed")
                with self.auth.store.lock():
                    self.assertEqual(self.auth.store.read(), before)
                self.assertEqual(len(self.api.requests), requests)

    def test_rate_limit_resume_rejects_unusable_credentials_or_missing_scope(self):
        for change, code in (
            ({"access_token": None}, "auth_required"),
            ({"scopes": ["openid"]}, "plan_not_authorized"),
            ({"refresh_pending": True}, "refresh_uncertain"),
            ({"refresh_pending": "false"}, "refresh_uncertain"),
        ):
            with self.subTest(change=change):
                self.login()
                self.auth.suspend("rate_limited")
                with self.auth.store.lock():
                    before = self.auth.store.read()
                    before["registrations"][self.api.client].update(change)
                    self.auth.store.write(before)
                requests = len(self.api.requests)
                with self.assertRaises(AuthError) as caught:
                    self.auth.resume_after_rate_limit(before["auth_epoch"])
                self.assertEqual(caught.exception.code, code)
                with self.auth.store.lock():
                    self.assertEqual(self.auth.store.read(), before)
                self.assertEqual(len(self.api.requests), requests)

    def test_rate_limit_resume_requires_current_non_boolean_integer_epoch(self):
        self.login()
        self.auth.suspend("rate_limited")
        with self.auth.store.lock():
            before = self.auth.store.read()
        requests = len(self.api.requests)
        for epoch in (True, None, "2", 2.0):
            with self.subTest(epoch=epoch), self.assertRaises(TypeError):
                self.auth.resume_after_rate_limit(epoch)
        with self.assertRaises(ValueError):
            self.auth.resume_after_rate_limit(-1)
        with self.assertRaises(AuthError) as caught:
            self.auth.resume_after_rate_limit(before["auth_epoch"] - 1)
        self.assertEqual(caught.exception.code, "auth_changed")
        with self.auth.store.lock():
            self.assertEqual(self.auth.store.read(), before)
        self.assertEqual(len(self.api.requests), requests)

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
        advapi.GetFileSecurityW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi.GetFileSecurityW.restype = wintypes.BOOL
        advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_void_p,
        ]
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
            self.assertTrue(
                advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(buffer, 1, 5, ctypes.byref(output), None)
            )
            try:
                sddl = ctypes.wstring_at(output)
                self.assertTrue(sddl.startswith("O:"))
                self.assertIn("D:P", sddl)
                owner = sddl[2 : sddl.index("D:P")]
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
            result = subprocess.run(
                [sys.executable, "-c", child, str(self.root)], check=False, capture_output=True, text=True, timeout=10
            )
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
                # 将线程中的断言或运行错误交回主测试线程，由 assertIsNone 显式判定失败。
                except Exception as exc:  # noqa: BLE001
                    self.thread_error = exc

            self.thread = threading.Thread(target=request)
            self.thread.start()
            return True

        return open_browser

    def test_invalid_state_and_duplicate_fields_cannot_consume_valid_attempt(self):
        browser = self.browser(
            lambda query: [{**query, "state": "incorrect"}, {**query, "code": ["one", "two"]}, query]
        )
        parameters = {"state": "test-state"}
        result = _wait_callback(parameters, open_browser=browser, timeout=3)
        self.thread.join(3)
        self.assertIsNone(self.thread_error)
        self.assertEqual(self.statuses, [400, 400, 200])
        self.assertEqual(result["code"], "synthetic-code")
        self.assertTrue(parameters["redirect_uri"].startswith("http://127.0.0.1:"))

    def test_declined_consent_is_not_exchanged(self):
        with self.assertRaises(AuthError) as caught:
            _wait_callback(
                {"state": "test"},
                open_browser=self.browser(lambda query: [{"state": query["state"], "error": "access_denied"}]),
                timeout=3,
            )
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
