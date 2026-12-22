import base64
import hashlib
import hmac

from django.test import TestCase, override_settings

from graph.tests import ApiMixin
from graph.turn import ice_servers_for, turn_credential

TURN_ON = dict(TURN_ENABLED=True, TURN_SECRET="s3cret", TURN_HOST="203.0.113.10", TURN_PORT=3478, TURN_TTL_SECONDS=600)


class TurnCredentialTests(TestCase):
    def test_credential_is_coturn_rest_hmac(self):
        expected = base64.b64encode(hmac.new(b"s3cret", b"1700000000:7", hashlib.sha1).digest()).decode()
        self.assertEqual(turn_credential("s3cret", "1700000000:7"), expected)

    @override_settings(**TURN_ON, TURN_TLS_HOST="", TURN_TLS_PORT=0)
    def test_ice_servers_expire_after_ttl(self):
        result = ice_servers_for(7, now=1_700_000_000)
        self.assertEqual(result["ttl"], 600)
        (server,) = result["ice_servers"]
        self.assertEqual(server["username"], "1700000600:7")
        self.assertEqual(server["credential"], turn_credential("s3cret", "1700000600:7"))
        self.assertEqual(
            server["urls"],
            ["turn:203.0.113.10:3478?transport=udp", "turn:203.0.113.10:3478?transport=tcp"],
        )

    @override_settings(**TURN_ON, TURN_TLS_HOST="turn.example.org", TURN_TLS_PORT=5349)
    def test_tls_url_only_with_host_and_port(self):
        urls = ice_servers_for(7, now=0)["ice_servers"][0]["urls"]
        self.assertEqual(urls[-1], "turns:turn.example.org:5349?transport=tcp")

    def test_off_without_full_config(self):
        for overrides in (
            dict(TURN_ON, TURN_ENABLED=False),
            dict(TURN_ON, TURN_SECRET=""),
            dict(TURN_ON, TURN_HOST=""),
        ):
            with self.subTest(overrides=overrides), override_settings(**overrides):
                self.assertEqual(ice_servers_for(7), {"ice_servers": [], "ttl": 0})


class TurnEndpointTests(ApiMixin, TestCase):
    def test_requires_login(self):
        from rest_framework.test import APIClient

        self.assertEqual(APIClient().get("/api/coach/realtime/ice/").status_code, 401)

    @override_settings(**TURN_ON, TURN_TLS_HOST="", TURN_TLS_PORT=0)
    def test_returns_credentials_for_user(self):
        client, user = self.auth()
        response = client.get("/api/coach/realtime/ice/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "no-store")
        (server,) = response.data["ice_servers"]
        expiry, uid = server["username"].split(":")
        self.assertEqual(uid, str(user.pk))
        self.assertEqual(server["credential"], turn_credential("s3cret", server["username"]))
        self.assertNotIn("s3cret", str(response.data))

    @override_settings(TURN_ENABLED=False)
    def test_empty_when_relay_off(self):
        client, _ = self.auth()
        response = client.get("/api/coach/realtime/ice/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["ice_servers"], [])
