from __future__ import annotations

from html.parser import HTMLParser
import os
from pathlib import Path
import re
import unittest

# Ensure required env vars exist before importing app
os.environ.setdefault("APP_PASSWORD", "test_password")
os.environ.setdefault("FLASK_SECRET_KEY", "test_secret")
os.environ.setdefault("PIHOLE_URL", "http://localhost:80")
os.environ.setdefault("PIHOLE_PASSWORD", "test_pi_pass")
os.environ.setdefault("CLIENT_IP", "192.168.1.100")

from app import app


class _ElementCollector(HTMLParser):
    """Minimal stdlib HTML parser to inspect rendered tags and attributes truthfully."""

    def __init__(self) -> None:
        super().__init__()
        self.anchors: list[dict[str, str]] = []
        self.buttons: list[dict[str, str]] = []
        self.elements_by_id: dict[str, dict[str, str]] = {}
        self.links: list[dict[str, str]] = []
        self.metas: list[dict[str, str]] = []
        self.scripts: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v or "") for k, v in attrs}
        attr_map["_tag"] = tag
        if "id" in attr_map and attr_map["id"]:
            self.elements_by_id[attr_map["id"]] = attr_map
        if tag == "a":
            self.anchors.append(attr_map)
        elif tag == "button":
            self.buttons.append(attr_map)
        elif tag == "link":
            self.links.append(attr_map)
        elif tag == "meta":
            self.metas.append(attr_map)
        elif tag == "script":
            self.scripts.append(attr_map)


class UiRoutesAndPwaTestCase(unittest.TestCase):
    """D1 Flask route, navigation, Dashboard preservation, and PWA cache tests (SVC-UI-001, SVC-UI-002)."""

    def setUp(self) -> None:
        self._orig_testing = app.config.get("TESTING")
        app.config["TESTING"] = True
        self.client = app.test_client()

    def tearDown(self) -> None:
        if self._orig_testing is None:
            app.config.pop("TESTING", None)
        else:
            app.config["TESTING"] = self._orig_testing

    def _authenticate(self) -> None:
        with self.client.session_transaction() as sess:
            sess["logged_in"] = True

    def _parse(self, html_text: str) -> _ElementCollector:
        parser = _ElementCollector()
        parser.feed(html_text)
        return parser

    def test_unauthenticated_services_redirects_to_login(self) -> None:
        response = self.client.get("/services")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers.get("Location", ""))
        self.assertNotIn(b"services.js", response.data)

    def test_authenticated_services_page_renders_controls_and_navigation(self) -> None:
        self._authenticate()
        response = self.client.get("/services")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        parsed = self._parse(html)

        # Shared header navigation with active indicator strictly on /services
        nav_links = [
            a for a in parsed.anchors if "nav-link" in a.get("class", "").split()
        ]
        nav_by_href = {a.get("href"): a for a in nav_links}
        self.assertIn("/", nav_by_href)
        self.assertIn("/services", nav_by_href)
        self.assertIn("active", nav_by_href["/services"].get("class", "").split())
        self.assertEqual(nav_by_href["/services"].get("aria-current"), "page")
        self.assertNotIn("active", nav_by_href["/"].get("class", "").split())
        self.assertNotEqual(nav_by_href["/"].get("aria-current"), "page")

        # Preserved header actions (Live Sync, Refresh, Logout)
        self.assertIn("connection-badge", parsed.elements_by_id)
        self.assertIn("Live Sync", html)
        self.assertIn("refresh-btn", parsed.elements_by_id)
        self.assertTrue(any(a.get("href") == "/logout" for a in parsed.anchors))

        # Required Services page UI controls & state regions
        for element_id in (
            "services-summary",
            "master-status-banner",
            "service-search",
            "category-filters",
            "services-loading",
            "services-error",
            "services-error-message",
            "services-retry-btn",
            "services-empty",
            "services-list",
            "toast-container",
        ):
            self.assertIn(element_id, parsed.elements_by_id, f"Missing #{element_id}")

        category_buttons = {
            btn.get("data-category")
            for btn in parsed.buttons
            if "category-pill" in btn.get("class", "").split()
        }
        self.assertEqual(
            category_buttons,
            {"All", "Social Media", "Video / Streaming", "Messaging", "Gaming"},
        )

        # Versioned static assets & PWA metadata
        script_srcs = [s.get("src", "") for s in parsed.scripts]
        self.assertTrue(any("/static/services.js?v=3" in src for src in script_srcs))
        self.assertTrue(any("socket.io" in src for src in script_srcs))

        link_hrefs = [lnk.get("href", "") for lnk in parsed.links]
        self.assertTrue(any("/static/style.css?v=3" in href for href in link_hrefs))
        self.assertTrue(any("manifest.json" in href for href in link_hrefs))
        self.assertTrue(any(lnk.get("rel") == "apple-touch-icon" for lnk in parsed.links))

        meta_names = {m.get("name") for m in parsed.metas}
        self.assertIn("theme-color", meta_names)
        self.assertIn("apple-mobile-web-app-capable", meta_names)

    def test_authenticated_dashboard_adds_navigation_and_preserves_telemetry_and_pwa(self) -> None:
        self._authenticate()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        parsed = self._parse(html)

        # Shared header navigation with active indicator strictly on /
        nav_links = [
            a for a in parsed.anchors if "nav-link" in a.get("class", "").split()
        ]
        nav_by_href = {a.get("href"): a for a in nav_links}
        self.assertIn("/", nav_by_href)
        self.assertIn("/services", nav_by_href)
        self.assertIn("active", nav_by_href["/"].get("class", "").split())
        self.assertEqual(nav_by_href["/"].get("aria-current"), "page")
        self.assertNotIn("active", nav_by_href["/services"].get("class", "").split())
        self.assertNotEqual(nav_by_href["/services"].get("aria-current"), "page")

        # Preserved header actions
        self.assertIn("connection-badge", parsed.elements_by_id)
        self.assertIn("refresh-btn", parsed.elements_by_id)
        self.assertTrue(any(a.get("href") == "/logout" for a in parsed.anchors))

        # Preserved Dashboard controls, Space hint, and all 4 telemetry tiles + #filter-group-value
        for element_id in (
            "status-hero",
            "status-display",
            "main-action-btn",
            "filter-group-value",
            "last-sync-time",
            "toast-container",
        ):
            self.assertIn(element_id, parsed.elements_by_id, f"Missing #{element_id}")

        for label in ("Target Client", "Filter Group", "Last Synced", "Discord Alerts"):
            self.assertIn(label, html)
        self.assertIn("<kbd>Space</kbd>", html)

        # Versioned static assets & PWA metadata
        script_srcs = [s.get("src", "") for s in parsed.scripts]
        self.assertTrue(any("/static/script.js?v=3" in src for src in script_srcs))

        link_hrefs = [lnk.get("href", "") for lnk in parsed.links]
        self.assertTrue(any("/static/style.css?v=3" in href for href in link_hrefs))
        self.assertTrue(any("manifest.json" in href for href in link_hrefs))
        self.assertTrue(any(lnk.get("rel") == "apple-touch-icon" for lnk in parsed.links))
        self.assertIn("navigator.serviceWorker.register('/static/sw.js')", html)

        meta_names = {m.get("name") for m in parsed.metas}
        self.assertIn("theme-color", meta_names)
        self.assertIn("apple-mobile-web-app-capable", meta_names)

    def test_service_worker_bumps_cache_version_and_registers_services_js(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        sw_source = (repo_root / "app" / "static" / "sw.js").read_text(encoding="utf-8")

        self.assertRegex(
            sw_source,
            r"""const\s+CACHE_NAME\s*=\s*['"]pihole-control-v3['"]\s*;""",
        )
        assets_match = re.search(r"const\s+ASSETS\s*=\s*\[(.*?)\]\s*;", sw_source, re.S)
        self.assertIsNotNone(assets_match, "ASSETS array missing in sw.js")
        assets_body = assets_match.group(1) if assets_match else ""
        for required_asset in (
            "'/'",
            "'/static/style.css'",
            "'/static/script.js'",
            "'/static/services.js'",
        ):
            self.assertIn(required_asset, assets_body)

        # Network-first fetch strategy retained
        self.assertIn("fetch(event.request).catch(() => caches.match(event.request))", sw_source)


if __name__ == "__main__":
    unittest.main()
