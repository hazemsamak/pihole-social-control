from __future__ import annotations

import contextlib
from dataclasses import FrozenInstanceError
import io
import os
import re
import unittest
from urllib.parse import quote, unquote

import requests

from app.services.pihole_client import DEFAULT_TIMEOUT, PiHoleClient, PiHoleServiceError
from app.services.service_catalog import (
    SERVICE_CATEGORIES,
    extract_managed_service_ids,
    get_service,
    is_managed_comment,
    list_services,
    managed_comment_tag,
)


class FakeResponse:
    """Minimal HTTP response object emitted by the D3.1 Pi-hole HTTP transport double."""

    def __init__(self, status_code: int, json_data=None, text: str = ""):
        self.status_code = status_code
        self._json_data = json_data
        self.text = text

    def json(self):
        if isinstance(self._json_data, Exception):
            raise self._json_data
        if self._json_data is None:
            raise ValueError("No JSON body")
        return self._json_data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakePiHoleTransport:
    """D3.1 spec-derived (unverified) fake Pi-hole v6 FTL HTTP boundary at requests.Session."""

    def __init__(
        self,
        *,
        groups: list[dict] | None = None,
        rules: list[dict] | None = None,
        sid_sequence: list[str] | None = None,
    ):
        self.groups: list[dict] = (
            [dict(g) for g in groups]
            if groups is not None
            else [{"id": 0, "name": "Default"}, {"id": 2, "name": "Social"}]
        )
        self.rules: list[dict] = [dict(r) for r in (rules or [])]
        self.sid_sequence = list(sid_sequence or ["fake-sid-001", "fake-sid-002"])
        self.active_sid: str | None = None
        self.calls: list[dict] = []
        self.post_auth_fault = None
        self.request_faults: list[tuple[str, str, object]] = []
        self.collision_mode: str = "http_409"
        self.client_headers = None

    def attach(self, client: PiHoleClient) -> None:
        client.base_url = "http://pihole.local"
        self.client_headers = client.session.headers
        client.session.post = self._handle_post  # type: ignore[method-assign]
        client.session.request = self._handle_request  # type: ignore[method-assign]

    def _next_sid(self) -> str:
        if self.sid_sequence:
            return self.sid_sequence.pop(0)
        return "fake-sid-fallback"

    def _consume_fault(self, method: str, path: str):
        for idx, (f_method, f_path_prefix, fault) in enumerate(self.request_faults):
            if f_method == method and path.startswith(f_path_prefix):
                self.request_faults.pop(idx)
                return fault
        return None

    def _handle_post(self, url: str, **kwargs):
        path = url.replace("http://pihole.local", "", 1)
        self.calls.append(
            {
                "method": "POST",
                "url": url,
                "path": path,
                "json": kwargs.get("json"),
                "timeout": kwargs.get("timeout"),
            }
        )
        if self.post_auth_fault is not None:
            fault = self.post_auth_fault
            self.post_auth_fault = None
            if isinstance(fault, Exception):
                raise fault
            return fault

        if path == "/api/auth/":
            self.active_sid = self._next_sid()
            return FakeResponse(200, {"session": {"valid": True, "sid": self.active_sid}})
        return FakeResponse(404, {"error": "not found"})

    def _handle_request(self, method: str, url: str, **kwargs):
        path = url.replace("http://pihole.local", "", 1)
        self.calls.append(
            {
                "method": method,
                "url": url,
                "path": path,
                "json": kwargs.get("json"),
                "timeout": kwargs.get("timeout"),
                "sid_header": self.client_headers.get("X-FTL-SID") if self.client_headers is not None else None,
            }
        )
        fault = self._consume_fault(method, path)
        if fault is not None:
            if isinstance(fault, Exception):
                raise fault
            return fault

        if method == "GET" and path == "/api/groups":
            return FakeResponse(200, {"groups": [dict(g) for g in self.groups]})

        if method == "GET" and path.startswith("/api/groups/"):
            name = unquote(path[len("/api/groups/"):])
            matches = [dict(g) for g in self.groups if g.get("name") == name]
            if not matches:
                return FakeResponse(404, {"groups": []})
            return FakeResponse(200, {"groups": matches})

        if method == "GET" and path == "/api/domains/deny/regex":
            return FakeResponse(200, {"domains": [dict(r) for r in self.rules]})

        if method == "POST" and path == "/api/domains/deny/regex":
            payload = dict(kwargs.get("json") or {})
            domain = payload.get("domain")
            if any(r.get("domain") == domain for r in self.rules):
                if self.collision_mode == "processed_errors":
                    return FakeResponse(
                        201,
                        {
                            "domains": [],
                            "processed": {
                                "success": [],
                                "errors": [
                                    {"item": domain, "error": "Unique constraint failed"}
                                ],
                            },
                        },
                    )
                return FakeResponse(
                    409,
                    {"error": {"key": "already_exists", "message": "Rule exists"}},
                )
            new_rule = {
                "domain": domain,
                "type": "deny",
                "kind": "regex",
                "comment": payload.get("comment"),
                "groups": list(payload.get("groups", [])),
                "enabled": payload.get("enabled", True),
            }
            self.rules.append(new_rule)
            return FakeResponse(
                201,
                {
                    "domains": [dict(new_rule)],
                    "processed": {"success": [{"item": domain}], "errors": []},
                },
            )

        if path.startswith("/api/domains/deny/regex/"):
            encoded_domain = path[len("/api/domains/deny/regex/"):]
            decoded_domain = unquote(encoded_domain)
            target = next((r for r in self.rules if r.get("domain") == decoded_domain), None)

            if method == "PUT":
                if target is None:
                    return FakeResponse(404, {"error": "not found"})
                payload = dict(kwargs.get("json") or {})
                target["type"] = payload.get("type", target.get("type"))
                target["kind"] = payload.get("kind", target.get("kind"))
                target["comment"] = payload.get("comment", target.get("comment"))
                target["groups"] = list(payload.get("groups", target.get("groups", [])))
                target["enabled"] = payload.get("enabled", target.get("enabled"))
                return FakeResponse(
                    200,
                    {
                        "domains": [dict(target)],
                        "processed": {"success": [{"item": decoded_domain}], "errors": []},
                    },
                )

            if method == "DELETE":
                if target is None:
                    return FakeResponse(404, {"error": "not found"})
                self.rules.remove(target)
                return FakeResponse(204, None, text="")

        return FakeResponse(404, {"error": "unexpected endpoint"})


class ServiceCatalogTestCase(unittest.TestCase):
    """D2 zero-mock pure logic tests for SVC-CAT-001."""

    EXPECTED_BY_CATEGORY = {
        "Social Media": [
            "facebook",
            "instagram",
            "x",
            "snapchat",
            "tiktok",
            "reddit",
            "pinterest",
        ],
        "Video / Streaming": ["youtube", "twitch", "netflix"],
        "Messaging": ["whatsapp", "telegram", "discord"],
        "Gaming": ["playstation", "xbox", "roblox", "steam"],
    }

    DOMAIN_SAMPLES = {
        "facebook": (["facebook.com", "www.facebook.com", "m.messenger.com", "static.fbcdn.net"], ["notfacebook.com", "facebook.com.evil.org"]),
        "instagram": (["instagram.com", "i.instagram.com", "scontent.cdninstagram.com"], ["fakeinstagram.com", "instagram.com.net"]),
        "x": (["x.com", "api.x.com", "twitter.com", "pbs.twimg.com", "t.co"], ["notx.com", "myx.com", "x.com.bad.org"]),
        "snapchat": (["snapchat.com", "app.snapchat.com", "cf-st.sc-cdn.net"], ["notsnapchat.com", "snapchat.com.org"]),
        "tiktok": (["tiktok.com", "www.tiktok.com", "v16.tiktokcdn.com"], ["nottiktok.com", "tiktok.com.example"]),
        "reddit": (["reddit.com", "old.reddit.com", "i.redd.it"], ["notreddit.com", "reddit.com.fake"]),
        "pinterest": (["pinterest.com", "i.pinimg.com", "pin.it"], ["notpinterest.com", "pinterest.com.bad"]),
        "youtube": (["youtube.com", "m.youtube.com", "youtu.be", "i.ytimg.com"], ["notyoutube.com", "youtube.com.evil"]),
        "twitch": (["twitch.tv", "gql.twitch.tv", "usher.ttvnw.net"], ["nottwitch.tv", "twitch.tv.org"]),
        "netflix": (["netflix.com", "www.netflix.com", "ipv4.nflxvideo.net"], ["notnetflix.com", "netflix.com.fake"]),
        "whatsapp": (["whatsapp.com", "web.whatsapp.com", "g.whatsapp.net"], ["notwhatsapp.com", "whatsapp.com.bad"]),
        "telegram": (["telegram.org", "web.telegram.org", "t.me"], ["nottelegram.org", "telegram.org.bad"]),
        "discord": (["discord.com", "cdn.discordapp.com", "discord.gg"], ["notdiscord.com", "discord.com.bad"]),
        "playstation": (["playstation.com", "store.playstation.com", "auth.api.sonyentertainmentnetwork.com"], ["notplaystation.com", "playstation.com.bad"]),
        "xbox": (["xbox.com", "account.xbox.com", "xsts.auth.xboxlive.com"], ["notxbox.com", "xbox.com.bad"]),
        "roblox": (["roblox.com", "www.roblox.com", "tr.rbxcdn.com"], ["notroblox.com", "roblox.com.bad"]),
        "steam": (["steampowered.com", "store.steampowered.com", "steamcommunity.com"], ["notsteampowered.com", "steamcommunity.com.bad"]),
    }

    def test_catalog_contains_all_17_services_across_four_ordered_categories(self):
        self.assertEqual(
            SERVICE_CATEGORIES,
            ("Social Media", "Video / Streaming", "Messaging", "Gaming"),
        )
        services = list_services()
        self.assertEqual(len(services), 17)

        ids = [s.id for s in services]
        regexes = [s.regex for s in services]
        self.assertEqual(len(ids), len(set(ids)), "Duplicate service IDs found")
        self.assertEqual(len(regexes), len(set(regexes)), "Duplicate service regexes found")

        grouped = {cat: [] for cat in SERVICE_CATEGORIES}
        for svc in services:
            self.assertIn(svc.category, SERVICE_CATEGORIES)
            self.assertTrue(
                svc.icon.startswith("fab fa-") or svc.icon.startswith("fas fa-"),
                f"Unexpected Font Awesome 6 Free icon class: {svc.icon}",
            )
            grouped[svc.category].append(svc.id)

        self.assertEqual(grouped, self.EXPECTED_BY_CATEGORY)

        # Catalog entries are immutable
        with self.assertRaises(FrozenInstanceError):
            services[0].name = "Mutated"  # type: ignore[misc]

    def test_catalog_regexes_match_primary_domains_and_are_posix_ere_compatible(self):
        non_posix_tokens = ("(?:", "(?=", "(?!", "(?<=", "(?<!", r"\b", r"\d", r"\w", r"\s", "*?", "+?")
        for svc in list_services():
            for token in non_posix_tokens:
                self.assertNotIn(token, svc.regex, f"{svc.id} regex uses non-POSIX-ERE token {token}")
            self.assertTrue(svc.regex.startswith("(^|\\.)"), f"{svc.id} regex must anchor start/subdomain")
            self.assertTrue(svc.regex.endswith("$"), f"{svc.id} regex must anchor end")

            compiled = re.compile(svc.regex)
            positives, negatives = self.DOMAIN_SAMPLES[svc.id]
            for domain in positives:
                self.assertIsNotNone(compiled.search(domain), f"{svc.id} failed to match {domain}")
            for domain in negatives:
                self.assertIsNone(compiled.search(domain), f"{svc.id} falsely matched {domain}")

    def test_managed_comment_format_and_ownership_matching(self):
        for svc in list_services():
            expected_comment = f"Social Control: {svc.name} [service:{svc.id}]"
            self.assertEqual(svc.comment, expected_comment)
            self.assertEqual(managed_comment_tag(svc.id), f"[service:{svc.id}]")
            self.assertTrue(is_managed_comment(svc.comment, svc.id))
            self.assertTrue(is_managed_comment(f"{svc.comment} (extra note)", svc.id))
            self.assertEqual(extract_managed_service_ids(svc.comment), (svc.id,))

        # Ensure short ID 'x' never matches 'xbox'
        xbox = get_service("xbox")
        self.assertIsNotNone(xbox)
        self.assertFalse(is_managed_comment(xbox.comment, "x"))

        # Unmanaged or malformed comments never match
        for bad_comment in (None, "", "Manual Pi-hole rule", "[service:unknown]", 123):
            self.assertFalse(is_managed_comment(bad_comment, "facebook"))
            self.assertEqual(extract_managed_service_ids(bad_comment), ())

    def test_get_service_rejects_unknown_and_arbitrary_inputs(self):
        invalid_inputs = [
            "",
            " ",
            "Facebook",
            " facebook ",
            "unknown",
            "facebook.com",
            r"(^|\.)facebook\.com$",
            "../facebook",
            "facebook;rm",
            None,
            123,
            ["facebook"],
        ]
        for bad_id in invalid_inputs:
            self.assertIsNone(get_service(bad_id), f"Expected None for invalid service_id={bad_id!r}")


class PiHoleServiceRulesTestCase(unittest.TestCase):
    """D3.1 spec-derived (unverified) HTTP-boundary tests for SVC-PIHOLE-001 & SVC-PIHOLE-002."""

    def setUp(self):
        self._orig_url = os.environ.get("PIHOLE_URL")
        self._orig_password = os.environ.get("PIHOLE_PASSWORD")

    def tearDown(self):
        if self._orig_url is None:
            os.environ.pop("PIHOLE_URL", None)
        else:
            os.environ["PIHOLE_URL"] = self._orig_url
        if self._orig_password is None:
            os.environ.pop("PIHOLE_PASSWORD", None)
        else:
            os.environ["PIHOLE_PASSWORD"] = self._orig_password

    def _make_client(self, transport: FakePiHoleTransport) -> PiHoleClient:
        os.environ["PIHOLE_URL"] = "http://pihole.local"
        os.environ["PIHOLE_PASSWORD"] = "test_secret_password"
        client = PiHoleClient()
        transport.attach(client)
        return client

    def _assert_no_forbidden_endpoints(self, transport: FakePiHoleTransport) -> None:
        for call in transport.calls:
            method = call["method"]
            path = call["path"]
            self.assertFalse(
                method == "PUT" and path.startswith("/api/groups/"),
                f"SVC-PIHOLE-001.INV-2 violated: called PUT {path}",
            )
            self.assertFalse(
                path.startswith("/api/clients"),
                f"SVC-PIHOLE-001.INV-2 violated: called {method} {path}",
            )
            self.assertFalse(
                path.startswith("/api/action/gravity"),
                f"SVC-PIHOLE-001.INV-2 violated: called {method} {path}",
            )

    def test_unknown_service_id_and_non_bool_rejected_before_any_http_call(self):
        transport = FakePiHoleTransport()
        client = self._make_client(transport)

        with self.assertRaises(ValueError):
            client.set_service_enabled("not_in_catalog", True)
        with self.assertRaises(ValueError):
            client.set_service_enabled("facebook.com", True)
        with self.assertRaises(ValueError):
            client.set_service_enabled("facebook", "true")  # type: ignore[arg-type]

        self.assertEqual(transport.calls, [], "No HTTP calls allowed on invalid service_id/enabled")

    def test_get_services_status_single_request_and_bounded_timeout(self):
        facebook = get_service("facebook")
        playstation = get_service("playstation")
        tiktok = get_service("tiktok")
        xbox = get_service("xbox")
        instagram = get_service("instagram")
        assert facebook and playstation and tiktok and xbox and instagram

        transport = FakePiHoleTransport(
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
                    "domain": xbox.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": xbox.comment,
                    "groups": [9],
                    "enabled": True,
                },
                {
                    "domain": instagram.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": "Manual user rule without tag",
                    "groups": [2],
                    "enabled": True,
                },
            ]
        )
        client = self._make_client(transport)

        result = client.get_services_status()

        self.assertEqual(result["categories"], list(SERVICE_CATEGORIES))
        self.assertEqual(result["total_count"], 17)
        self.assertEqual(result["active_count"], 2)

        by_id = {svc["id"]: svc for svc in result["services"]}
        self.assertTrue(by_id["facebook"]["enabled"])
        self.assertTrue(by_id["playstation"]["enabled"])
        self.assertFalse(by_id["tiktok"]["enabled"])
        self.assertFalse(by_id["xbox"]["enabled"])
        self.assertFalse(by_id["instagram"]["enabled"])

        regex_get_calls = [
            c for c in transport.calls if c["method"] == "GET" and c["path"] == "/api/domains/deny/regex"
        ]
        self.assertEqual(len(regex_get_calls), 1, "Must fetch regex rules in a single GET request")
        for call in transport.calls:
            self.assertEqual(call["timeout"], DEFAULT_TIMEOUT)

    def test_r1_enable_absent_managed_rule_posts_to_social_group_with_zero_reread(self):
        tiktok = get_service("tiktok")
        facebook = get_service("facebook")
        assert tiktok and facebook

        transport = FakePiHoleTransport(
            rules=[
                {
                    "domain": tiktok.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": tiktok.comment,
                    "groups": [2],
                    "enabled": True,
                }
            ]
        )
        client = self._make_client(transport)

        result = client.set_service_enabled("facebook", True)

        self.assertEqual(
            result,
            {
                "service": {
                    "id": "facebook",
                    "name": "Facebook",
                    "category": "Social Media",
                    "icon": facebook.icon,
                    "enabled": True,
                },
                "active_count": 2,
                "total_count": 17,
            },
        )
        post_calls = [
            c for c in transport.calls if c["method"] == "POST" and c["path"] == "/api/domains/deny/regex"
        ]
        self.assertEqual(len(post_calls), 1)
        self.assertEqual(
            post_calls[0]["json"],
            {
                "domain": facebook.regex,
                "comment": facebook.comment,
                "groups": [2],
                "enabled": True,
            },
        )
        regex_gets = [
            c for c in transport.calls if c["method"] == "GET" and c["path"] == "/api/domains/deny/regex"
        ]
        self.assertEqual(len(regex_gets), 1, "Must not re-read Pi-hole after write")
        self._assert_no_forbidden_endpoints(transport)

    def test_r2_enable_existing_disabled_or_detached_rule_puts_encoded_path_preserving_metadata(self):
        facebook = get_service("facebook")
        playstation = get_service("playstation")
        assert facebook and playstation

        transport = FakePiHoleTransport(
            rules=[
                {
                    "domain": facebook.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": facebook.comment,
                    "groups": [2],
                    "enabled": False,
                },
                {
                    "domain": playstation.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": f"{playstation.comment} (shared)",
                    "groups": [5],
                    "enabled": True,
                },
            ]
        )
        client = self._make_client(transport)

        res_fb = client.set_service_enabled("facebook", True)
        self.assertTrue(res_fb["service"]["enabled"])
        self.assertEqual(res_fb["active_count"], 1)

        res_ps = client.set_service_enabled("playstation", True)
        self.assertTrue(res_ps["service"]["enabled"])
        self.assertEqual(res_ps["active_count"], 2)

        put_calls = [c for c in transport.calls if c["method"] == "PUT"]
        self.assertEqual(len(put_calls), 2)

        expected_fb_path = f"/api/domains/deny/regex/{quote(facebook.regex, safe='')}"
        expected_ps_path = f"/api/domains/deny/regex/{quote(playstation.regex, safe='')}"
        self.assertEqual(put_calls[0]["path"], expected_fb_path)
        self.assertEqual(
            put_calls[0]["json"],
            {
                "type": "deny",
                "kind": "regex",
                "comment": facebook.comment,
                "groups": [2],
                "enabled": True,
            },
        )
        self.assertEqual(put_calls[1]["path"], expected_ps_path)
        self.assertEqual(
            put_calls[1]["json"],
            {
                "type": "deny",
                "kind": "regex",
                "comment": f"{playstation.comment} (shared)",
                "groups": [5, 2],
                "enabled": True,
            },
        )
        for put in put_calls:
            encoded_segment = put["path"][len("/api/domains/deny/regex/"):]
            for raw_char in ("^", "$", "(", ")", "|", "\\"):
                self.assertNotIn(raw_char, encoded_segment)
        self._assert_no_forbidden_endpoints(transport)

    def test_r3_disable_sole_social_group_rule_deletes_encoded_path(self):
        snapchat = get_service("snapchat")
        tiktok = get_service("tiktok")
        assert snapchat and tiktok

        transport = FakePiHoleTransport(
            rules=[
                {
                    "domain": snapchat.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": snapchat.comment,
                    "groups": [2],
                    "enabled": True,
                },
                {
                    "domain": tiktok.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": tiktok.comment,
                    "groups": [2],
                    "enabled": True,
                },
            ]
        )
        client = self._make_client(transport)

        result = client.set_service_enabled("snapchat", False)

        self.assertFalse(result["service"]["enabled"])
        self.assertEqual(result["active_count"], 1)
        self.assertEqual(result["total_count"], 17)

        delete_calls = [c for c in transport.calls if c["method"] == "DELETE"]
        self.assertEqual(len(delete_calls), 1)
        self.assertEqual(
            delete_calls[0]["path"],
            f"/api/domains/deny/regex/{quote(snapchat.regex, safe='')}",
        )
        regex_gets = [
            c for c in transport.calls if c["method"] == "GET" and c["path"] == "/api/domains/deny/regex"
        ]
        self.assertEqual(len(regex_gets), 1)
        self._assert_no_forbidden_endpoints(transport)

    def test_r4_disable_idempotent_when_absent_or_concurrent_delete_404(self):
        snapchat = get_service("snapchat")
        assert snapchat

        # Case 1: Absent at GET time -> no-op with zero writes
        transport_absent = FakePiHoleTransport(rules=[])
        client_absent = self._make_client(transport_absent)
        result_absent = client_absent.set_service_enabled("snapchat", False)
        self.assertFalse(result_absent["service"]["enabled"])
        self.assertEqual(result_absent["active_count"], 0)
        write_calls = [
            c for c in transport_absent.calls if c["method"] in ("POST", "PUT", "DELETE") and c["path"] != "/api/auth/"
        ]
        self.assertEqual(write_calls, [])

        # Case 2: Present at GET time, concurrently deleted before DELETE -> 404 treated as disabled
        transport_race = FakePiHoleTransport(
            rules=[
                {
                    "domain": snapchat.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": snapchat.comment,
                    "groups": [2],
                    "enabled": True,
                }
            ]
        )
        transport_race.request_faults.append(
            ("DELETE", "/api/domains/deny/regex/", FakeResponse(404, {"error": "already gone"}))
        )
        client_race = self._make_client(transport_race)
        result_race = client_race.set_service_enabled("snapchat", False)
        self.assertFalse(result_race["service"]["enabled"])
        self.assertEqual(result_race["active_count"], 0)

    def test_r5_missing_social_group_raises_error_never_writes_default_group_0(self):
        transport = FakePiHoleTransport(groups=[{"id": 0, "name": "Default"}])
        client = self._make_client(transport)

        with self.assertRaises(PiHoleServiceError):
            client.get_services_status()
        with self.assertRaises(PiHoleServiceError):
            client.set_service_enabled("facebook", True)

        domain_calls = [c for c in transport.calls if c["path"].startswith("/api/domains")]
        self.assertEqual(domain_calls, [], "SVC-PIHOLE-001.INV-1: must never touch domains when Social group is missing")

    def test_r5_timeout_unreachable_non2xx_and_processed_errors_raise_service_error(self):
        facebook = get_service("facebook")
        assert facebook

        # Timeout on GET /api/domains/deny/regex
        t_timeout_get = FakePiHoleTransport()
        t_timeout_get.request_faults.append(
            ("GET", "/api/domains/deny/regex", requests.Timeout("read timed out"))
        )
        with self.assertRaises(PiHoleServiceError):
            self._make_client(t_timeout_get).get_services_status()

        # Timeout on login
        t_timeout_login = FakePiHoleTransport()
        t_timeout_login.post_auth_fault = requests.Timeout("connect timed out")
        with self.assertRaises(PiHoleServiceError):
            self._make_client(t_timeout_login).set_service_enabled("facebook", True)

        # ConnectionError on POST write
        t_conn = FakePiHoleTransport()
        t_conn.request_faults.append(
            ("POST", "/api/domains/deny/regex", requests.ConnectionError("refused"))
        )
        with self.assertRaises(PiHoleServiceError):
            self._make_client(t_conn).set_service_enabled("facebook", True)

        # HTTP 500 on POST write
        t_500 = FakePiHoleTransport()
        t_500.request_faults.append(
            ("POST", "/api/domains/deny/regex", FakeResponse(500, {"error": "internal"}))
        )
        with self.assertRaises(PiHoleServiceError):
            self._make_client(t_500).set_service_enabled("facebook", True)

        # HTTP 500 on PUT write
        t_put_500 = FakePiHoleTransport(
            rules=[
                {
                    "domain": facebook.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": facebook.comment,
                    "groups": [2],
                    "enabled": False,
                }
            ]
        )
        t_put_500.request_faults.append(
            ("PUT", "/api/domains/deny/regex/", FakeResponse(500, {"error": "internal"}))
        )
        with self.assertRaises(PiHoleServiceError):
            self._make_client(t_put_500).set_service_enabled("facebook", True)

        # HTTP 500 on DELETE write (only 404 is allowed on DELETE)
        t_del_500 = FakePiHoleTransport(
            rules=[
                {
                    "domain": facebook.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": facebook.comment,
                    "groups": [2],
                    "enabled": True,
                }
            ]
        )
        t_del_500.request_faults.append(
            ("DELETE", "/api/domains/deny/regex/", FakeResponse(500, {"error": "internal"}))
        )
        with self.assertRaises(PiHoleServiceError):
            self._make_client(t_del_500).set_service_enabled("facebook", False)

        # HTTP 200/201 with non-empty processed.errors on POST and PUT
        t_proc_err = FakePiHoleTransport()
        t_proc_err.request_faults.append(
            (
                "POST",
                "/api/domains/deny/regex",
                FakeResponse(
                    201,
                    {
                        "domains": [],
                        "processed": {
                            "success": [],
                            "errors": [{"item": facebook.regex, "error": "Invalid regex"}],
                        },
                    },
                ),
            )
        )
        with self.assertRaises(PiHoleServiceError):
            self._make_client(t_proc_err).set_service_enabled("facebook", True)

        t_put_proc_err = FakePiHoleTransport(
            rules=[
                {
                    "domain": facebook.regex,
                    "type": "deny",
                    "kind": "regex",
                    "comment": facebook.comment,
                    "groups": [2],
                    "enabled": False,
                }
            ]
        )
        t_put_proc_err.request_faults.append(
            (
                "PUT",
                "/api/domains/deny/regex/",
                FakeResponse(
                    200,
                    {
                        "domains": [],
                        "processed": {
                            "success": [],
                            "errors": [{"item": facebook.regex, "error": "Write rejected"}],
                        },
                    },
                ),
            )
        )
        with self.assertRaises(PiHoleServiceError):
            self._make_client(t_put_proc_err).set_service_enabled("facebook", True)

    def test_401_reauthentication_retry_for_reads_and_writes(self):
        transport = FakePiHoleTransport(sid_sequence=["sid-initial", "sid-refreshed-1", "sid-refreshed-2"])
        client = self._make_client(transport)

        # Trigger 401 on GET /api/domains/deny/regex
        transport.request_faults.append(
            ("GET", "/api/domains/deny/regex", FakeResponse(401, {"error": "Unauthorized"}))
        )
        status = client.get_services_status()
        self.assertEqual(status["total_count"], 17)
        self.assertEqual(client.sid, "sid-refreshed-1")

        # Trigger 401 on POST /api/domains/deny/regex
        transport.request_faults.append(
            ("POST", "/api/domains/deny/regex", FakeResponse(401, {"error": "Unauthorized"}))
        )
        toggle = client.set_service_enabled("facebook", True)
        self.assertTrue(toggle["service"]["enabled"])
        self.assertEqual(client.sid, "sid-refreshed-2")

        auth_calls = [c for c in transport.calls if c["path"] == "/api/auth/"]
        self.assertEqual(len(auth_calls), 3)
        post_domain_calls = [
            c for c in transport.calls if c["method"] == "POST" and c["path"] == "/api/domains/deny/regex"
        ]
        self.assertEqual(len(post_domain_calls), 2)
        self.assertEqual(post_domain_calls[0]["sid_header"], "sid-refreshed-1")
        self.assertEqual(post_domain_calls[1]["sid_header"], "sid-refreshed-2")
        for call in transport.calls:
            self.assertEqual(call["timeout"], DEFAULT_TIMEOUT)

    def test_unmanaged_rules_untouched_and_duplicate_regex_collision_raises_error(self):
        facebook = get_service("facebook")
        assert facebook
        unmanaged_rule = {
            "domain": facebook.regex,
            "type": "deny",
            "kind": "regex",
            "comment": "Manual admin regex",
            "groups": [0],
            "enabled": True,
        }

        for collision_mode in ("http_409", "processed_errors"):
            with self.subTest(collision_mode=collision_mode):
                transport = FakePiHoleTransport(rules=[unmanaged_rule])
                transport.collision_mode = collision_mode
                client = self._make_client(transport)

                # Unmanaged rule is ignored on status read
                status = client.get_services_status()
                fb_status = next(s for s in status["services"] if s["id"] == "facebook")
                self.assertFalse(fb_status["enabled"])

                # Disabling does not touch or delete unmanaged rule
                disable_result = client.set_service_enabled("facebook", False)
                self.assertFalse(disable_result["service"]["enabled"])
                self.assertEqual(transport.rules, [unmanaged_rule])

                # Enabling attempts POST (never PUT) and surfaces PiHoleServiceError on collision
                with self.assertRaises(PiHoleServiceError):
                    client.set_service_enabled("facebook", True)

                self.assertEqual(transport.rules, [unmanaged_rule])
                put_or_delete = [c for c in transport.calls if c["method"] in ("PUT", "DELETE")]
                self.assertEqual(put_or_delete, [])

    def test_multi_group_managed_rule_disable_preserves_other_groups_and_metadata(self):
        instagram = get_service("instagram")
        assert instagram

        for initial_enabled in (True, False):
            with self.subTest(initial_enabled=initial_enabled):
                managed_comment = f"{instagram.comment} (family)"
                transport = FakePiHoleTransport(
                    rules=[
                        {
                            "domain": instagram.regex,
                            "type": "deny",
                            "kind": "regex",
                            "comment": managed_comment,
                            "groups": [2, 7],
                            "enabled": initial_enabled,
                        }
                    ]
                )
                client = self._make_client(transport)

                result = client.set_service_enabled("instagram", False)

                self.assertFalse(result["service"]["enabled"])
                self.assertEqual(result["active_count"], 0)
                delete_calls = [c for c in transport.calls if c["method"] == "DELETE"]
                self.assertEqual(delete_calls, [], "Must NOT delete a multi-group managed rule")

                put_calls = [c for c in transport.calls if c["method"] == "PUT"]
                self.assertEqual(len(put_calls), 1)
                self.assertEqual(
                    put_calls[0]["path"],
                    f"/api/domains/deny/regex/{quote(instagram.regex, safe='')}",
                )
                self.assertEqual(
                    put_calls[0]["json"],
                    {
                        "type": "deny",
                        "kind": "regex",
                        "comment": managed_comment,
                        "groups": [7],
                        "enabled": initial_enabled,
                    },
                )
                self.assertEqual(len(transport.rules), 1)
                self.assertEqual(transport.rules[0]["groups"], [7])
                self.assertEqual(transport.rules[0]["enabled"], initial_enabled)
                self.assertEqual(transport.rules[0]["comment"], managed_comment)

    def test_detached_managed_rule_missing_social_group_is_safe_noop_on_disable(self):
        x_svc = get_service("x")
        assert x_svc
        detached_rule = {
            "domain": x_svc.regex,
            "type": "deny",
            "kind": "regex",
            "comment": x_svc.comment,
            "groups": [7],
            "enabled": True,
        }
        transport = FakePiHoleTransport(rules=[detached_rule])
        client = self._make_client(transport)

        result = client.set_service_enabled("x", False)

        self.assertFalse(result["service"]["enabled"])
        self.assertEqual(result["active_count"], 0)
        mutating_calls = [
            c for c in transport.calls if c["method"] in ("POST", "PUT", "DELETE") and c["path"] != "/api/auth/"
        ]
        self.assertEqual(mutating_calls, [], "Detached managed rule must be a safe no-op without deletion")
        self.assertEqual(transport.rules, [detached_rule])

    def test_secret_hygiene_never_leaks_password_or_sid_in_errors_or_logs(self):
        secret_password = "SUPER_SECRET_PIHOLE_PASS_999"
        secret_sid = "SUPER_SECRET_SID_888"

        transport = FakePiHoleTransport(sid_sequence=[secret_sid])
        os.environ["PIHOLE_URL"] = "http://pihole.local"
        os.environ["PIHOLE_PASSWORD"] = secret_password
        client = PiHoleClient()
        transport.attach(client)

        # Case 1: Login fails with exception echoing password
        transport.post_auth_fault = requests.ConnectionError(
            f"Connection failed for password={secret_password}"
        )
        stdout_buf = io.StringIO()
        with contextlib.redirect_stdout(stdout_buf):
            with self.assertRaises(PiHoleServiceError) as err_ctx:
                client.get_services_status()

        self.assertNotIn(secret_password, str(err_ctx.exception))
        self.assertNotIn(secret_password, stdout_buf.getvalue())

        # Case 2: Authenticated request fails with exception/response echoing SID and password
        transport.request_faults.append(
            (
                "POST",
                "/api/domains/deny/regex",
                requests.Timeout(f"timeout with sid={secret_sid} password={secret_password}"),
            )
        )
        stdout_buf2 = io.StringIO()
        with contextlib.redirect_stdout(stdout_buf2):
            with self.assertRaises(PiHoleServiceError) as err_ctx2:
                client.set_service_enabled("facebook", True)

        self.assertNotIn(secret_password, str(err_ctx2.exception))
        self.assertNotIn(secret_sid, str(err_ctx2.exception))
        self.assertNotIn(secret_password, stdout_buf2.getvalue())
        self.assertNotIn(secret_sid, stdout_buf2.getvalue())

        # Case 3: Upstream HTTP 500 body echoing SID and password never leaks into error
        transport.request_faults.append(
            (
                "POST",
                "/api/domains/deny/regex",
                FakeResponse(
                    500,
                    {"error": f"leaked {secret_password} {secret_sid}"},
                    text=f"leaked {secret_password} {secret_sid}",
                ),
            )
        )
        stdout_buf3 = io.StringIO()
        with contextlib.redirect_stdout(stdout_buf3):
            with self.assertRaises(PiHoleServiceError) as err_ctx3:
                client.set_service_enabled("facebook", True)

        self.assertNotIn(secret_password, str(err_ctx3.exception))
        self.assertNotIn(secret_sid, str(err_ctx3.exception))
        self.assertNotIn(secret_password, stdout_buf3.getvalue())
        self.assertNotIn(secret_sid, stdout_buf3.getvalue())


if __name__ == "__main__":
    unittest.main()
