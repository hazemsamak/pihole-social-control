from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote

import requests

from .service_catalog import (
    SERVICE_CATEGORIES,
    ServiceDefinition,
    extract_managed_service_ids,
    get_service,
    is_managed_comment,
    list_services,
)

DEFAULT_TIMEOUT = 10


class PiHoleServiceError(Exception):
    """Sanitized exception raised when Pi-hole service-rule operations fail."""


class PiHoleClient:
    def __init__(self):
        self.base_url = os.getenv('PIHOLE_URL')
        self.password = os.getenv('PIHOLE_PASSWORD')
        self.sid = None
        self.session = requests.Session()

    def _redact_secrets(self, text: str) -> str:
        sanitized = text
        for secret in (self.password, self.sid):
            if secret:
                sanitized = sanitized.replace(secret, "[REDACTED]")
        return sanitized

    def login(self):
        """Authenticates with PiHole and gets the SID."""
        url = f"{self.base_url}/api/auth/"
        payload = {"password": self.password}
        try:
            response = self.session.post(url, json=payload, timeout=DEFAULT_TIMEOUT)
            response.raise_for_status()
            data = response.json()
            if data.get("session", {}).get("valid"):
                self.sid = data["session"]["sid"]
                # Set X-FTL-SID header for future requests
                self.session.headers.update({"X-FTL-SID": self.sid})
                print(f"DEBUG: Login success. SID: {self.sid[:5]}...")
                return True
            else:
                print(f"Login failed: {self._redact_secrets(str(data))}")
                return False
        except Exception as e:
            print(f"Error logging in: {self._redact_secrets(str(e))}")
            return False

    def logout(self):
        """Terminates the Pi-hole session."""
        if not self.sid:
            return
            
        url = f"{self.base_url}/api/auth"
        try:
            print(f"DEBUG: Logging out from PiHole with SID: {self.sid[:5]}...")
            self.session.delete(url, params={"sid": self.sid})
        except Exception as e:
            print(f"Error logging out from PiHole: {e}")
        finally:
            self.sid = None
            if "X-FTL-SID" in self.session.headers:
                del self.session.headers["X-FTL-SID"]

    def _ensure_auth(self):
        if not self.sid:
            return self.login()
        return True

    def request(self, method, endpoint, **kwargs):
        """Sends an authenticated request, automatically re-authenticating if session expired (401)."""
        if not self._ensure_auth():
            return None

        kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
        url = f"{self.base_url}{endpoint}" if endpoint.startswith("/") else f"{self.base_url}/{endpoint}"
        try:
            response = self.session.request(method, url, **kwargs)
            if response.status_code == 401:
                print("DEBUG: Received 401 Unauthorized, session expired. Re-authenticating...")
                self.sid = None
                if "X-FTL-SID" in self.session.headers:
                    del self.session.headers["X-FTL-SID"]
                if self.login():
                    response = self.session.request(method, url, **kwargs)
                else:
                    print("DEBUG: Re-authentication failed.")
                    return None
            return response
        except Exception as e:
            print(f"Error making request to {url}: {self._redact_secrets(str(e))}")
            return None

    def toggle_group(self, group_name="Social", enable=True):
        """Enables or disables a group."""
        if enable:
            payload = {"enabled": True}
        else:
            payload = {
                "name": group_name,
                "comment": "Social Media", 
                "enabled": False
            }
            
        try:
            print(f"DEBUG: Toggling group {group_name} to {enable}. Payload: {payload}")
            response = self.request("PUT", f"/api/groups/{group_name}", json=payload)
            if response is not None and response.status_code in [200, 204]:
                return True
            else:
                status = response.status_code if response is not None else "No Response"
                text = response.text if response is not None else ""
                print(f"Failed to toggle group: {status} {text}")
                return False
        except Exception as e:
            print(f"Error toggling group: {e}")
            return False

    def get_group_id(self, group_name):
        """Fetches the numeric ID of a group by name."""
        try:
            response = self.request("GET", "/api/groups")
            if response is not None and response.status_code == 200:
                groups = response.json()
                if isinstance(groups, dict) and 'groups' in groups:
                     groups = groups['groups']
                
                if isinstance(groups, list):
                    for g in groups:
                         if g.get('name') == group_name:
                             return g.get('id')
                
                resp_spec = self.request("GET", f"/api/groups/{group_name}")
                if resp_spec is not None and resp_spec.status_code == 200:
                    data = resp_spec.json()
                    if isinstance(data, list) and len(data) > 0:
                        return data[0].get('id')
                    elif isinstance(data, dict):
                        return data.get('id')
                        
            print(f"DTO: Could not find ID for group {group_name}")
            return None
        except Exception as e:
            print(f"Error getting group ID: {e}")
            return None

    def add_client_to_group(self, client_ip, group_name="Social"):
        """Adds a client and assigns it to the group."""
        group_id = self.get_group_id(group_name)
        if group_id is None:
            print("Failed to resolve Group ID. Cannot add client.")
            return False
            
        payload = {
            "client": client_ip,
            "comment": "Social Media User",
            "groups": [group_id]
        }
        
        try:
            print(f"DEBUG: Adding client {client_ip} to group {group_id}")
            response = self.request("POST", "/api/clients/", json=payload)
            if response is not None and response.status_code in [200, 201]:
                return True
            else:
                return False
        except Exception as e:
            print(f"Error adding client: {e}")
            return False

    def remove_client(self, client_ip):
        """Removes the client."""
        try:
            print(f"DEBUG: Removing client {client_ip}")
            response = self.request("DELETE", f"/api/clients/{client_ip}")
            if response is not None and response.status_code in [200, 204, 404]:
                return True
            else:
                return False
        except Exception as e:
            print(f"Error removing client: {e}")
            return False

    def get_status(self, group_name="Social"):
        """Gets the status (Blocked/Unblocked)."""
        try:
            response = self.request("GET", f"/api/groups/{group_name}")
            if response is not None and response.status_code == 200:
                data = response.json()
                
                # Handle nested 'groups' key (PiHole v6 structure)
                if isinstance(data, dict) and 'groups' in data:
                    data = data['groups']

                # Handle potential list response
                if isinstance(data, list):
                    if len(data) > 0:
                        data = data[0]
                    else:
                        print("DEBUG: Empty groups list found")
                        return "Unblocked" 
                
                is_enabled = data.get("enabled")
                return "Blocked" if is_enabled else "Unblocked"
        except Exception as e:
            print(f"Error checking status: {e}")
            
        return "Unknown"

    def set_social_block(self, client_ip, enabled=True):
        """High-level method to block/unblock a client from social media."""
        if not self._ensure_auth():
            return "Error"

        group_name = "Social"
        
        if enabled:
            # Step 1: Enable the "Social" group
            if self.toggle_group(group_name, enable=True):
                # Step 2: Add the client to this group
                if self.add_client_to_group(client_ip, group_name):
                    return "Blocked"
        else:
            # Step 1: Disable the "Social" group
            if self.toggle_group(group_name, enable=False):
                # Step 2: Remove the client
                if self.remove_client(client_ip):
                    return "Unblocked"
        
        return "Error"

    def _resolve_service_group_id(self, group_name: str) -> int:
        group_id = self.get_group_id(group_name)
        if not isinstance(group_id, int) or isinstance(group_id, bool):
            raise PiHoleServiceError(f"Pi-hole group '{group_name}' could not be resolved")
        if group_name != "Default" and group_id == 0:
            raise PiHoleServiceError(f"Refusing to assign group '{group_name}' to Default group 0")
        return group_id

    def _fetch_regex_deny_rules(self) -> list[dict[str, Any]]:
        response = self.request("GET", "/api/domains/deny/regex")
        if response is None:
            raise PiHoleServiceError("Unable to reach Pi-hole regex deny rules endpoint")
        if not (200 <= response.status_code < 300):
            raise PiHoleServiceError(
                f"Pi-hole failed to list regex deny rules (HTTP {response.status_code})"
            )
        try:
            data = response.json()
        except Exception as exc:
            raise PiHoleServiceError("Invalid JSON response from Pi-hole") from exc

        if isinstance(data, dict) and isinstance(data.get("domains"), list):
            raw_rules = data["domains"]
        elif isinstance(data, list):
            raw_rules = data
        else:
            raise PiHoleServiceError("Unexpected Pi-hole regex deny rules payload")

        rules: list[dict[str, Any]] = []
        for item in raw_rules:
            if not isinstance(item, dict):
                continue
            rule_type = item.get("type")
            rule_kind = item.get("kind")
            if rule_type is not None and rule_type != "deny":
                continue
            if rule_kind is not None and rule_kind != "regex":
                continue
            rules.append(item)
        return rules

    @staticmethod
    def _extract_group_ids(rule: dict[str, Any]) -> list[int]:
        raw_groups = rule.get("groups")
        if not isinstance(raw_groups, list):
            return []
        group_ids: list[int] = []
        for gid in raw_groups:
            if isinstance(gid, int) and not isinstance(gid, bool) and gid not in group_ids:
                group_ids.append(gid)
        return group_ids

    @staticmethod
    def _index_managed_rules(
        rules: list[dict[str, Any]],
    ) -> dict[str, list[dict[str, Any]]]:
        indexed: dict[str, list[dict[str, Any]]] = {}
        for rule in rules:
            for service_id in extract_managed_service_ids(rule.get("comment")):
                indexed.setdefault(service_id, []).append(rule)
        return indexed

    @classmethod
    def _is_service_active(
        cls,
        managed_rules: list[dict[str, Any]],
        social_group_id: int,
    ) -> bool:
        for rule in managed_rules:
            if rule.get("enabled") is True and social_group_id in cls._extract_group_ids(rule):
                return True
        return False

    @staticmethod
    def _encode_rule_endpoint(rule_domain: str) -> str:
        return f"/api/domains/deny/regex/{quote(rule_domain, safe='')}"

    @staticmethod
    def _parse_optional_json(response: Any) -> Any:
        if getattr(response, "status_code", None) == 204:
            return None
        try:
            return response.json()
        except ValueError as exc:
            text = getattr(response, "text", "")
            if not text:
                return None
            raise PiHoleServiceError("Invalid JSON response from Pi-hole") from exc

    def _assert_write_succeeded(self, response: Any, *, allow_404: bool = False) -> None:
        if response is None:
            raise PiHoleServiceError("Unable to reach Pi-hole while updating service rule")

        status_code = response.status_code
        if allow_404 and status_code == 404:
            return
        if not (200 <= status_code < 300):
            raise PiHoleServiceError(
                f"Pi-hole rejected service rule update (HTTP {status_code})"
            )

        data = self._parse_optional_json(response)
        if isinstance(data, dict):
            processed = data.get("processed")
            if isinstance(processed, dict):
                errors = processed.get("errors")
                if isinstance(errors, list) and len(errors) > 0:
                    raise PiHoleServiceError(
                        "Pi-hole reported errors while updating service rule"
                    )
            if data.get("error"):
                raise PiHoleServiceError(
                    "Pi-hole reported an error while updating service rule"
                )

    @staticmethod
    def _serialize_service(service: ServiceDefinition, enabled: bool) -> dict[str, Any]:
        return {
            "id": service.id,
            "name": service.name,
            "category": service.category,
            "icon": service.icon,
            "enabled": enabled,
        }

    @staticmethod
    def _resolve_rule_domain(existing_rule: dict[str, Any], service: ServiceDefinition) -> str:
        rule_domain = existing_rule.get("domain")
        if isinstance(rule_domain, str) and rule_domain:
            return rule_domain
        return service.regex

    @staticmethod
    def _resolve_rule_comment(existing_rule: dict[str, Any], service: ServiceDefinition) -> str:
        rule_comment = existing_rule.get("comment")
        if is_managed_comment(rule_comment, service.id):
            return rule_comment
        return service.comment

    def _put_managed_rule(
        self,
        existing_rule: dict[str, Any],
        service: ServiceDefinition,
        *,
        groups: list[int],
        enabled: bool,
    ) -> None:
        rule_domain = self._resolve_rule_domain(existing_rule, service)
        payload = {
            "type": "deny",
            "kind": "regex",
            "comment": self._resolve_rule_comment(existing_rule, service),
            "groups": groups,
            "enabled": enabled,
        }
        response = self.request(
            "PUT",
            self._encode_rule_endpoint(rule_domain),
            json=payload,
        )
        self._assert_write_succeeded(response, allow_404=False)

    def _enable_service_rule(
        self,
        service: ServiceDefinition,
        managed_rules: list[dict[str, Any]],
        social_group_id: int,
    ) -> None:
        if not managed_rules:
            payload = {
                "domain": service.regex,
                "comment": service.comment,
                "groups": [social_group_id],
                "enabled": True,
            }
            response = self.request("POST", "/api/domains/deny/regex", json=payload)
            self._assert_write_succeeded(response, allow_404=False)
            return

        existing_rule = next(
            (rule for rule in managed_rules if rule.get("domain") == service.regex),
            managed_rules[0],
        )
        existing_groups = self._extract_group_ids(existing_rule)
        if existing_rule.get("enabled") is True and social_group_id in existing_groups:
            return

        updated_groups = list(existing_groups)
        if social_group_id not in updated_groups:
            updated_groups.append(social_group_id)

        self._put_managed_rule(
            existing_rule,
            service,
            groups=updated_groups,
            enabled=True,
        )

    def _disable_service_rules(
        self,
        service: ServiceDefinition,
        managed_rules: list[dict[str, Any]],
        social_group_id: int,
    ) -> None:
        if not managed_rules:
            return

        for existing_rule in managed_rules:
            existing_groups = self._extract_group_ids(existing_rule)
            if social_group_id not in existing_groups:
                # Managed rule is already detached from the Social group; leave untouched.
                continue

            remaining_groups = [gid for gid in existing_groups if gid != social_group_id]
            if remaining_groups:
                existing_enabled = existing_rule.get("enabled")
                preserved_enabled = (
                    existing_enabled if isinstance(existing_enabled, bool) else True
                )
                self._put_managed_rule(
                    existing_rule,
                    service,
                    groups=remaining_groups,
                    enabled=preserved_enabled,
                )
            else:
                rule_domain = self._resolve_rule_domain(existing_rule, service)
                response = self.request(
                    "DELETE",
                    self._encode_rule_endpoint(rule_domain),
                )
                self._assert_write_succeeded(response, allow_404=True)

    def get_services_status(self, group_name: str = "Social") -> dict[str, Any]:
        """Return status for all curated services from a single Pi-hole regex list read."""
        social_group_id = self._resolve_service_group_id(group_name)
        rules = self._fetch_regex_deny_rules()
        managed_by_service = self._index_managed_rules(rules)

        services_payload: list[dict[str, Any]] = []
        active_count = 0
        for service in list_services():
            is_enabled = self._is_service_active(
                managed_by_service.get(service.id, []),
                social_group_id,
            )
            if is_enabled:
                active_count += 1
            services_payload.append(self._serialize_service(service, is_enabled))

        return {
            "services": services_payload,
            "categories": list(SERVICE_CATEGORIES),
            "active_count": active_count,
            "total_count": len(services_payload),
        }

    def set_service_enabled(
        self,
        service_id: str,
        enabled: bool,
        group_name: str = "Social",
    ) -> dict[str, Any]:
        """Enable or disable a single curated service inside Pi-hole's Social group."""
        service = get_service(service_id)
        if service is None:
            raise ValueError(f"Unknown service: {service_id!r}")
        if not isinstance(enabled, bool):
            raise ValueError("Field 'enabled' must be a boolean")

        social_group_id = self._resolve_service_group_id(group_name)
        rules = self._fetch_regex_deny_rules()
        managed_by_service = self._index_managed_rules(rules)
        managed_rules = managed_by_service.get(service.id, [])

        if enabled:
            self._enable_service_rule(service, managed_rules, social_group_id)
        else:
            self._disable_service_rules(service, managed_rules, social_group_id)

        catalog = list_services()
        active_count = 0
        for item in catalog:
            if item.id == service.id:
                is_active = enabled
            else:
                is_active = self._is_service_active(
                    managed_by_service.get(item.id, []),
                    social_group_id,
                )
            if is_active:
                active_count += 1

        return {
            "service": self._serialize_service(service, enabled),
            "active_count": active_count,
            "total_count": len(catalog),
        }
