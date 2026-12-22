from __future__ import annotations

from datetime import timedelta

from django.contrib.auth import get_user_model
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APIRequestFactory
from rest_framework_simplejwt.tokens import RefreshToken

from accounts.models import AuthSession, Profile
from accounts.services import issue_tokens

User = get_user_model()


@override_settings(
    AUTH_COOKIE_MODE=True,
    AUTH_REFRESH_COOKIE_NAME="wg_refresh",
    AUTH_REFRESH_COOKIE_PATH="/api/auth/cookie/",
    AUTH_REFRESH_COOKIE_SECURE=True,
    AUTH_REFRESH_COOKIE_SAMESITE="Lax",
)
class CookieSessionMigrationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="cookie@example.test", email="cookie@example.test", password="Str0ng-Passw0rd!"
        )
        Profile.objects.create(user=self.user, email_verified_at=timezone.now())
        self.factory = APIRequestFactory()
        self.client = APIClient(enforce_csrf_checks=True)

    def _legacy_session(self):
        request = self.factory.post("/api/auth/login/")
        tokens = issue_tokens(self.user, request)
        return tokens, AuthSession.objects.get(pk=tokens["session_id"])

    def _csrf(self):
        response = self.client.get("/api/auth/session/mode/")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["cookie_mode"])
        return self.client.cookies["csrftoken"].value

    def _post(self, path, body, csrf):
        return self.client.post(path, body, format="json", HTTP_X_CSRFTOKEN=csrf)

    def test_new_login_moves_refresh_to_secure_httponly_cookie(self):
        response = self.client.post(
            "/api/auth/login/",
            {"email": self.user.email, "password": "Str0ng-Passw0rd!"},
            format="json",
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("access", response.data)
        self.assertNotIn("refresh", response.data)
        cookie = response.cookies["wg_refresh"]
        self.assertTrue(cookie["httponly"])
        self.assertTrue(cookie["secure"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertEqual(cookie["path"], "/api/auth/cookie/")
        self.assertIn("csrftoken", response.cookies)

    def test_migration_rotates_and_revokes_legacy_refresh_before_client_clears_it(self):
        legacy, session = self._legacy_session()
        old_jti = str(RefreshToken(legacy["refresh"])["jti"])
        csrf = self._csrf()
        response = self._post("/api/auth/cookie/migrate/", {"refresh": legacy["refresh"]}, csrf)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertNotIn("refresh", response.data)
        self.assertEqual(response.data["session_id"], session.pk)
        new_refresh = self.client.cookies["wg_refresh"].value
        self.assertNotEqual(new_refresh, legacy["refresh"])
        self.assertTrue(BlacklistedToken.objects.filter(token__jti=old_jti).exists())
        session.refresh_from_db()
        self.assertEqual(session.jti, str(RefreshToken(new_refresh)["jti"]))
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access']}")
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)
        # Turning the flag off must not make the rotated legacy token valid again.
        with override_settings(AUTH_COOKIE_MODE=False):
            rollback = self.client.post("/api/auth/refresh/", {"refresh": legacy["refresh"]}, format="json")
        self.assertEqual(rollback.status_code, 401)

    def test_expired_legacy_session_is_rejected_without_clearing_an_existing_cookie(self):
        legacy, _session = self._legacy_session()
        expired = RefreshToken(legacy["refresh"])
        expired.set_exp(lifetime=timedelta(seconds=-1))
        self.client.cookies["wg_refresh"] = "prior-cookie"
        self.client.cookies["wg_refresh"]["path"] = "/api/auth/cookie/"
        csrf = self._csrf()

        response = self._post(
            "/api/auth/cookie/migrate/", {"refresh": str(expired)}, csrf
        )

        self.assertEqual(response.status_code, 401)
        self.assertNotIn("wg_refresh", response.cookies)
        self.assertEqual(self.client.cookies["wg_refresh"].value, "prior-cookie")

    def test_cookie_refresh_requires_csrf_and_rotates_the_shared_browser_cookie(self):
        _legacy, session = self._legacy_session()
        old_jti = str(RefreshToken(_legacy["refresh"])["jti"])
        # The cookie can only be submitted to this auth route; browser code cannot read it.
        self.client.cookies["wg_refresh"] = _legacy["refresh"]
        self.client.cookies["wg_refresh"]["path"] = "/api/auth/cookie/"
        self._csrf()
        rejected = self.client.post("/api/auth/cookie/refresh/", {}, format="json")
        self.assertEqual(rejected.status_code, 403)
        csrf = self.client.cookies["csrftoken"].value
        response = self._post("/api/auth/cookie/refresh/", {}, csrf)
        self.assertEqual(response.status_code, 200, response.data)
        new_refresh = self.client.cookies["wg_refresh"].value
        self.assertNotEqual(new_refresh, _legacy["refresh"])
        self.assertEqual(response.data["session_id"], session.pk)
        self.assertTrue(BlacklistedToken.objects.filter(token__jti=old_jti).exists())
        # A second tab that submitted the stale value cannot roll the shared session back.
        self.client.cookies["wg_refresh"] = _legacy["refresh"]
        self.client.cookies["wg_refresh"]["path"] = "/api/auth/cookie/"
        stale = self._post("/api/auth/cookie/refresh/", {}, csrf)
        self.assertEqual(stale.status_code, 401)
        self.assertNotIn("wg_refresh", stale.cookies)
        session.refresh_from_db()
        self.assertEqual(session.jti, str(RefreshToken(new_refresh)["jti"]))

    def test_cookie_logout_revokes_only_the_current_session_and_clears_cookie(self):
        bundle, session = self._legacy_session()
        self.client.cookies["wg_refresh"] = bundle["refresh"]
        self.client.cookies["wg_refresh"]["path"] = "/api/auth/cookie/"
        csrf = self._csrf()
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {bundle['access']}")
        response = self._post("/api/auth/cookie/logout/", {}, csrf)
        self.assertEqual(response.status_code, 200, response.data)
        session.refresh_from_db()
        self.assertIsNotNone(session.revoked_at)
        cleared = response.cookies["wg_refresh"]
        self.assertEqual(cleared.value, "")
        self.assertEqual(cleared["max-age"], 0)

    @override_settings(AUTH_COOKIE_MODE=False)
    def test_cookie_mode_and_migration_routes_remain_inert_until_enabled(self):
        mode = self.client.get("/api/auth/session/mode/")
        self.assertEqual(mode.status_code, 200)
        self.assertFalse(mode.data["cookie_mode"])
        migration = self.client.post("/api/auth/cookie/migrate/", {}, format="json")
        self.assertEqual(migration.status_code, 404)


@override_settings(AUTH_COOKIE_MODE=False)
class BearerRefreshTests(TestCase):
    def setUp(self):
        from uuid import uuid4
        from django.core.cache import cache
        cache.clear()
        self.user = User.objects.create_user(username="rotation@example.test")
        self.client = APIClient()
        self.bundle = issue_tokens(self.user, APIRequestFactory().post("/api/auth/login/"))
        self.body = {"refresh": self.bundle["refresh"], "retry_id": str(uuid4())}

    def refresh(self, body):
        return self.client.post("/api/auth/refresh/", body, format="json")

    def test_interrupted_exchange_requires_same_nonce_and_current_successor(self):
        from uuid import uuid4
        first = self.refresh(self.body)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first["Cache-Control"], "no-store")
        self.assertEqual(self.refresh({"refresh": self.body["refresh"]}).status_code, 401)
        self.assertEqual(self.refresh({**self.body, "retry_id": str(uuid4())}).status_code, 401)
        retry = self.refresh(self.body)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.data["session_id"], self.bundle["session_id"])
        self.assertEqual(retry.data["refresh"], first.data["refresh"])
        self.assertEqual(self.refresh({"refresh": first.data["refresh"]}).status_code, 200)
        self.assertEqual(self.refresh(self.body).status_code, 401)

    def test_logout_blocks_recovery(self):
        from accounts.services import revoke_session
        self.assertEqual(self.refresh(self.body).status_code, 200)
        revoke_session(AuthSession.objects.get(pk=self.bundle["session_id"]))
        self.assertEqual(self.refresh(self.body).status_code, 401)

    def test_expired_recovery_entry_never_reopens_a_session(self):
        from django.core.cache import cache
        self.assertEqual(self.refresh(self.body).status_code, 200)
        cache.clear()
        self.assertEqual(self.refresh(self.body).status_code, 401)
