from __future__ import annotations

import contextlib
import io
import os
import unittest
from unittest.mock import patch
from urllib.parse import unquote

import requests

# Ensure required app env vars exist before importing app
os.environ.setdefault("APP_PASSWORD", "test_password")
os.environ.setdefault("FLASK_SECRET_KEY", "test_secret")
os.environ.setdefault("PIHOLE_URL", "http://pihole.local")
os.environ.setdefault("PIHOLE_PASSWORD", "test_pi_pass")
os.environ.setdefault("CLIENT_IP", "192.168.1.100")

from app import app, socketio
from app.services.pihole_client import PiHoleClient
from app.services.service_catalog import SERVICE_CATEGORIES, get_service
from tests.test_pihole_services import FakePiHoleTransport, FakeResponse


class ApiFakePiHoleTransport(FakePiHoleTransport):
    """Extends the D3.1 Pi-hole v6 transport fake with master-switch group/client endpoints."""

    def __init__(self, *, social_enabled: bool = False, **kwargs):
        super().__init__(**kwargs)
        for group in self.groups:
            if group.get("name") == "Social":
                group.setdefault("enabled", social_enabled)
        self.clients: list[dict] = []

    def _record_call(self, method: str, url: str, path: str, kwargs: dict) -> None:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "path": path,
                "json": kwargs.get("json"),
                "timeout": kwargs.get("timeout"),
                "sid_header": self.client_headers.get("X-FTL-SID")
                if self.client_headers is not None
                else None,
            }
        )

    def _handle_request(self, method: str, url: str, **kwargs):
        path = url.replace("http://pihole.local", "", 1)

        if method == "PUT" and path.startswith("/api/groups/"):
            self._record_call(method, url, path, kwargs)
            name = unquote(path[len("/api/groups/"):])
            payload = dict(kwargs.get("json") or {})
            for group in self.groups:
                if group.get("name") == name:
                    group["enabled"] = bool(payload.get("enabled", False))
                    return FakeResponse(200, {"groups": [dict(group)]})
            return FakeResponse(404, {"error": "group not found"})

        if method == "POST" and path == "/api/clients/":
            self._record_call(method, url, path, kwargs)
            payload = dict(kwargs.get("json") or {})
            self.clients.append(payload)
            return FakeResponse(201, {"clients": [payload]})

        if method == "DELETE" and path.startswith("/api/clients/"):
            self._record_call(method, url, path, kwargs)
            client_ip = unquote(path[len("/api/clients/"):])
            self.clients = [c for c in self.clients if c.get("client") != client_ip]
            return FakeResponse(204, None, text="")

        return super()._handle_request(method, url, **kwargs)


class ServicesApiAndSyncTestCase(unittest.TestCase):
    """D1 Flask/Socket.IO + D3.1 spec-derived (unverified) HTTP boundary tests for SVC-API-001 & SVC-SYNC-001."""

    SECRET_PASSWORD = "super_secret_pihole_pw_98765"
    SECRET_SID = "secret-ftl-sid-abcde-54321"
    DISCORD_URL = "https://discord.example/api/webhooks/test-channel"

    def setUp(self):
        self._orig_pihole_client = app.config.get("PIHOLE_CLIENT")
        self._orig_testing = app.config.get("TESTING")
        self._orig_env = {
            key: os.environ.get(key)
            for key in ("PIHOLE_URL", "PIHOLE_PASSWORD", "DISCORD_WEBHOOK_URL")
        }

        os.environ["PIHOLE_URL"] = "http://pihole.local"
        os.environ["PIHOLE_PASSWORD"] = self.SECRET_PASSWORD
        os.environ["DISCORD_WEBHOOK_URL"] = self.DISCORD_URL

        app.config["TESTING"] = True
        self._sio_clients = []
        self.discord_calls: list[dict] = []

        self._discord_patcher = patch(
            "requests.post", side_effect=self._fake_discord_post
        )
        self._discord_patcher.start()

        self.transport = ApiFakePiHoleTransport(sid_sequence=[self.SECRET_SID])
        self._install_transport(self.transport)
        self.client = app.test_client()

    def tearDown(self):
        for sio_client in self._sio_clients:
            if sio_client.is_connected():
                sio_client.disconnect()
        self._discord_patcher.stop()

        app.config["PIHOLE_CLIENT"] = self._orig_pihole_client
        if self._orig_testing is None:
            app.config.pop("TESTING", None)
        else:
            app.config["TESTING"] = self._orig_testing

        for key, value in self._orig_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _fake_discord_post(self, url: str, **kwargs):
        self.discord_calls.append({"url": url, "json": kwargs.get("json")})
        return FakeResponse(204, None, text="")

    def _install_transport(self, transport: ApiFakePiHoleTransport) -> PiHoleClient:
        pihole_client = PiHoleClient()
        transport.attach(pihole_client)
        app.config["PIHOLE_CLIENT"] = pihole_client
        return pihole_client

    def _login_client(self, flask_client=None):
        target = flask_client or self.client
        with target.session_transaction() as sess:
            sess["logged_in"] = True
        return target

    def _connect_socketio(self, flask_client=None):
        sio_client = socketio.test_client(app, flask_test_client=flask_client)
        self._sio_clients.append(sio_client)
        return sio_client

    def test_unauthenticated_services_endpoints_return_401_without_pihole_calls(self):
        resp_get = self.client.get("/api/v1/services")
        self.assertEqual(resp_get.status_code, 401)
        self.assertEqual(
            resp_get.get_json(),
            {"error": "Unauthorized", "message": "Session expired"},
        )

        resp_post = self.client.post(
            "/api/v1/services/facebook/toggle",
            json={"enabled": True},
        )
        self.assertEqual(resp_post.status_code, 401)
        self.assertEqual(
            resp_post.get_json(),
            {"error": "Unauthorized", "message": "Session expired"},
        )

        # Auth boundary runs before catalog lookup so unauthenticated callers cannot enumerate IDs
        resp_unknown = self.client.post(
            "/api/v1/services/does_not_exist/toggle",
            data="not json",
            content_type="text/plain",
        )
        self.assertEqual(resp_unknown.status_code, 401)
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(self.discord_calls, [])

    def test_get_services_returns_catalog_states_categories_and_counts(self):
        facebook = get_service("facebook")
        playstation = get_service("playstation")
        tiktok = get_service("tiktok")
        instagram = get_service("instagram")
        assert facebook and playstation and tiktok and instagram

        self.transport = ApiFakePiHoleTransport(
            sid_sequence=[self.SECRET_SID],
            rules=[
                {
                    "domain": facebook.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": facebook.comment,
                    "groups": [2],
                    "enabled": True,
                },
                {
                    "domain": playstation.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": playstation.comment,
                    "groups": [2, 9],
                    "enabled": True,
                },
                {
                    "domain": tiktok.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": tiktok.comment,
                    "groups": [2],
                    "enabled": False,
                },
                {
                    "domain": instagram.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": "Manual unmanaged rule",
                    "groups": [2],
                    "enabled": True,
                },
            ],
        )
        self._install_transport(self.transport)
        self._login_client()

        response = self.client.get("/api/v1/services")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(
            set(data.keys()),
            {"services", "categories", "active_count", "total_count"},
        )
        self.assertEqual(data["categories"], list(SERVICE_CATEGORIES))
        self.assertEqual(data["total_count"], 17)
        self.assertEqual(data["active_count"], 2)
        self.assertEqual(len(data["services"]), 17)

        for item in data["services"]:
            self.assertEqual(
                set(item.keys()),
                {"id", "name", "category", "icon", "enabled"},
            )
            self.assertIsInstance(item["enabled"], bool)

        by_id = {item["id"]: item for item in data["services"]}
        self.assertTrue(by_id["facebook"]["enabled"])
        self.assertTrue(by_id["playstation"]["enabled"])
        self.assertFalse(by_id["tiktok"]["enabled"])
        self.assertFalse(by_id["instagram"]["enabled"])

        regex_get_calls = [
            c
            for c in self.transport.calls
            if c["method"] == "GET" and c["path"] == "/api/domains/deny/regex"
        ]
        self.assertEqual(len(regex_get_calls), 1)

    def test_get_services_upstream_errors_return_sanitized_502(self):
        self._login_client()

        # Case 1: Missing "Social" group
        missing_group_transport = ApiFakePiHoleTransport(
            groups=[{"id": 0, "name": "Default"}],
            sid_sequence=[self.SECRET_SID],
        )
        self._install_transport(missing_group_transport)

        resp_missing = self.client.get("/api/v1/services")
        self.assertEqual(resp_missing.status_code, 502)
        self.assertEqual(
            resp_missing.get_json(),
            {
                "error": "Upstream Error",
                "message": "Unable to load services from Pi-hole",
            },
        )

        # Case 2: Transport error containing password and SID must never leak in response or logs
        fault_transport = ApiFakePiHoleTransport(sid_sequence=[self.SECRET_SID])
        fault_transport.request_faults.append(
            (
                "GET",
                "/api/domains/deny/regex",
                requests.ConnectionError(
                    f"connection failed password={self.SECRET_PASSWORD} sid={self.SECRET_SID}"
                ),
            )
        )
        self._install_transport(fault_transport)

        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            resp_fault = self.client.get("/api/v1/services")

        self.assertEqual(resp_fault.status_code, 502)
        self.assertEqual(
            resp_fault.get_json(),
            {
                "error": "Upstream Error",
                "message": "Unable to load services from Pi-hole",
            },
        )
        raw_body = resp_fault.get_data(as_text=True)
        combined_logs = stdout_buf.getvalue() + stderr_buf.getvalue()
        for sensitive in (self.SECRET_PASSWORD, self.SECRET_SID, "Traceback"):
            self.assertNotIn(sensitive, raw_body)
            self.assertNotIn(sensitive, combined_logs)

    def test_toggle_unknown_service_returns_404_before_pihole(self):
        self._login_client()

        for bad_id in ("unknown", "Facebook", "facebook.com", "not-a-service"):
            response = self.client.post(
                f"/api/v1/services/{bad_id}/toggle",
                json={"enabled": True},
            )
            self.assertEqual(response.status_code, 404, f"Expected 404 for {bad_id!r}")
            self.assertEqual(
                response.get_json(),
                {"success": False, "message": "Unknown service"},
            )

        self.assertEqual(self.transport.calls, [])
        self.assertEqual(self.discord_calls, [])

    def test_toggle_invalid_content_type_and_non_boolean_payloads_return_400_before_pihole(self):
        self._login_client()
        sio_client = self._connect_socketio(self.client)
        self.assertTrue(sio_client.is_connected())
        sio_client.get_received("/")

        # Wrong Content-Type carrying valid JSON text (CSRF guard: no force=True)
        resp_text_plain = self.client.post(
            "/api/v1/services/facebook/toggle",
            data='{"enabled": true}',
            content_type="text/plain",
        )
        self.assertEqual(resp_text_plain.status_code, 400)
        self.assertEqual(
            resp_text_plain.get_json(),
            {"success": False, "message": "Field 'enabled' must be a boolean"},
        )

        # Malformed JSON with application/json Content-Type
        resp_bad_json = self.client.post(
            "/api/v1/services/facebook/toggle",
            data="{invalid json",
            content_type="application/json",
        )
        self.assertEqual(resp_bad_json.status_code, 400)
        self.assertEqual(
            resp_bad_json.get_json(),
            {"success": False, "message": "Field 'enabled' must be a boolean"},
        )

        # Non-object JSON payloads (must not crash on .get())
        for raw_json in ("[true]", "true", '"true"', "123", "null"):
            resp_non_obj = self.client.post(
                "/api/v1/services/facebook/toggle",
                data=raw_json,
                content_type="application/json",
            )
            self.assertEqual(resp_non_obj.status_code, 400, f"Expected 400 for body {raw_json}")
            self.assertEqual(
                resp_non_obj.get_json(),
                {"success": False, "message": "Field 'enabled' must be a boolean"},
            )

        # Missing or non-boolean 'enabled' values (including int 1/0 and strings)
        invalid_payloads = [
            {},
            {"action": "block"},
            {"enabled": "true"},
            {"enabled": "false"},
            {"enabled": 1},
            {"enabled": 0},
            {"enabled": None},
            {"enabled": {}},
            {"enabled": []},
        ]
        for payload in invalid_payloads:
            resp = self.client.post(
                "/api/v1/services/facebook/toggle",
                json=payload,
            )
            self.assertEqual(resp.status_code, 400, f"Expected 400 for payload {payload!r}")
            self.assertEqual(
                resp.get_json(),
                {"success": False, "message": "Field 'enabled' must be a boolean"},
            )

        self.assertEqual(self.transport.calls, [])
        self.assertEqual(sio_client.get_received("/"), [])
        self.assertEqual(self.discord_calls, [])

    def test_toggle_service_enable_and_disable_success_with_zero_reread(self):
        self._login_client()
        facebook = get_service("facebook")
        assert facebook

        # Enable facebook
        resp_on = self.client.post(
            "/api/v1/services/facebook/toggle",
            json={"enabled": True},
        )
        self.assertEqual(resp_on.status_code, 200)
        self.assertEqual(
            resp_on.get_json(),
            {
                "success": True,
                "service": {
                    "id": "facebook",
                    "name": "Facebook",
                    "category": "Social Media",
                    "icon": facebook.icon,
                    "enabled": True,
                },
                "active_count": 1,
                "total_count": 17,
            },
        )
        regex_gets_after_enable = [
            c
            for c in self.transport.calls
            if c["method"] == "GET" and c["path"] == "/api/domains/deny/regex"
        ]
        self.assertEqual(len(regex_gets_after_enable), 1, "Zero post-write Pi-hole re-reads allowed")

        # Disable facebook
        self.transport.calls.clear()
        resp_off = self.client.post(
            "/api/v1/services/facebook/toggle",
            json={"enabled": False},
        )
        self.assertEqual(resp_off.status_code, 200)
        self.assertEqual(
            resp_off.get_json(),
            {
                "success": True,
                "service": {
                    "id": "facebook",
                    "name": "Facebook",
                    "category": "Social Media",
                    "icon": facebook.icon,
                    "enabled": False,
                },
                "active_count": 0,
                "total_count": 17,
            },
        )
        regex_gets_after_disable = [
            c
            for c in self.transport.calls
            if c["method"] == "GET" and c["path"] == "/api/domains/deny/regex"
        ]
        self.assertEqual(len(regex_gets_after_disable), 1, "Zero post-write Pi-hole re-reads allowed")
        self.assertEqual(self.discord_calls, [])

    def test_toggle_service_upstream_error_returns_sanitized_502_without_emit_or_discord(self):
        self._login_client()
        sio_client = self._connect_socketio(self.client)
        self.assertTrue(sio_client.is_connected())
        sio_client.get_received("/")

        self.transport.request_faults.append(
            (
                "POST",
                "/api/domains/deny/regex",
                requests.ConnectionError(
                    f"write failed password={self.SECRET_PASSWORD} sid={self.SECRET_SID}"
                ),
            )
        )

        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            resp = self.client.post(
                "/api/v1/services/facebook/toggle",
                json={"enabled": True},
            )

        self.assertEqual(resp.status_code, 502)
        self.assertEqual(
            resp.get_json(),
            {"success": False, "message": "Failed to update service in Pi-hole"},
        )
        raw_body = resp.get_data(as_text=True)
        combined_logs = stdout_buf.getvalue() + stderr_buf.getvalue()
        for sensitive in (self.SECRET_PASSWORD, self.SECRET_SID, "Traceback"):
            self.assertNotIn(sensitive, raw_body)
            self.assertNotIn(sensitive, combined_logs)

        self.assertEqual(sio_client.get_received("/"), [])
        self.assertEqual(self.discord_calls, [])

        # Missing "Social" group on toggle also returns sanitized 502 with zero side effects
        missing_group_transport = ApiFakePiHoleTransport(
            groups=[{"id": 0, "name": "Default"}],
            sid_sequence=[self.SECRET_SID],
        )
        self._install_transport(missing_group_transport)
        resp_missing = self.client.post(
            "/api/v1/services/facebook/toggle",
            json={"enabled": True},
        )
        self.assertEqual(resp_missing.status_code, 502)
        self.assertEqual(
            resp_missing.get_json(),
            {"success": False, "message": "Failed to update service in Pi-hole"},
        )
        self.assertEqual(sio_client.get_received("/"), [])
        self.assertEqual(self.discord_calls, [])

    def test_socketio_rejects_unauthenticated_connect_and_samesite_lax_configured(self):
        self.assertEqual(app.config.get("SESSION_COOKIE_SAMESITE"), "Lax")

        unauth_sio = self._connect_socketio()
        self.assertFalse(
            unauth_sio.is_connected(),
            "Unauthenticated Socket.IO client must be rejected at connect",
        )

        unauth_flask_client = app.test_client()
        unauth_sio_with_client = self._connect_socketio(unauth_flask_client)
        self.assertFalse(
            unauth_sio_with_client.is_connected(),
            "Socket.IO client with unauthenticated Flask session must be rejected",
        )

        # Even when an authenticated user toggles a service, unauthenticated clients stay disconnected and receive nothing
        self._login_client()
        resp = self.client.post(
            "/api/v1/services/facebook/toggle",
            json={"enabled": True},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(unauth_sio.is_connected())
        self.assertEqual(unauth_sio.queue, [])
        with self.assertRaises(RuntimeError):
            unauth_sio.get_received("/")

    def test_socketio_authenticated_receives_service_change_and_discord_boundary_enforced(self):
        self._login_client()
        sio_client = self._connect_socketio(self.client)
        self.assertTrue(sio_client.is_connected())
        sio_client.get_received("/")

        # Toggle service ON -> emits service_change, zero Discord webhooks
        resp_on = self.client.post(
            "/api/v1/services/facebook/toggle",
            json={"enabled": True},
        )
        self.assertEqual(resp_on.status_code, 200)

        events_on = [e for e in sio_client.get_received("/") if e["name"] == "service_change"]
        self.assertEqual(len(events_on), 1)
        self.assertEqual(
            events_on[0]["args"],
            [{"service_id": "facebook", "enabled": True, "active_count": 1}],
        )
        self.assertEqual(self.discord_calls, [])

        # Toggle service OFF -> emits service_change, zero Discord webhooks
        resp_off = self.client.post(
            "/api/v1/services/facebook/toggle",
            json={"enabled": False},
        )
        self.assertEqual(resp_off.status_code, 200)

        events_off = [e for e in sio_client.get_received("/") if e["name"] == "service_change"]
        self.assertEqual(len(events_off), 1)
        self.assertEqual(
            events_off[0]["args"],
            [{"service_id": "facebook", "enabled": False, "active_count": 0}],
        )
        self.assertEqual(self.discord_calls, [])

        # Backward compatibility & non-hollow Discord boundary check on /api/v1/social/*
        resp_status = self.client.get("/api/v1/social/status")
        self.assertEqual(resp_status.status_code, 200)
        self.assertEqual(resp_status.get_json(), {"status": "Unblocked"})

        resp_master = self.client.post(
            "/api/v1/social/toggle",
            json={"action": "block"},
        )
        self.assertEqual(resp_master.status_code, 200)
        self.assertEqual(resp_master.get_json(), {"success": True, "status": "Blocked"})

        status_events = [e for e in sio_client.get_received("/") if e["name"] == "status_change"]
        self.assertEqual(len(status_events), 1)
        self.assertEqual(status_events[0]["args"], [{"status": "Blocked"}])
        self.assertEqual(len(self.discord_calls), 1)
        self.assertEqual(self.discord_calls[0]["url"], self.DISCORD_URL)
        self.assertIn("Blocked", self.discord_calls[0]["json"]["content"])


if __name__ == "__main__":
    unittest.main()
