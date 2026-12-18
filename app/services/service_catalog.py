from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any


SERVICE_CATEGORIES: tuple[str, ...] = (
    "Social Media",
    "Video / Streaming",
    "Messaging",
    "Gaming",
)

_MANAGED_TAG_PATTERN = re.compile(r"\[service:([a-z0-9_-]+)\]")


@dataclass(frozen=True)
class ServiceDefinition:
    """Immutable metadata for a curated blockable service."""

    id: str
    name: str
    category: str
    icon: str
    regex: str
    comment: str


def managed_comment_tag(service_id: str) -> str:
    """Return the deterministic ownership tag embedded in Pi-hole rule comments."""
    return f"[service:{service_id}]"


def _build_service(
    service_id: str,
    name: str,
    category: str,
    icon: str,
    regex: str,
) -> ServiceDefinition:
    return ServiceDefinition(
        id=service_id,
        name=name,
        category=category,
        icon=icon,
        regex=regex,
        comment=f"Social Control: {name} {managed_comment_tag(service_id)}",
    )


_CATALOG: tuple[ServiceDefinition, ...] = (
    # Social Media (7)
    _build_service(
        service_id="facebook",
        name="Facebook",
        category="Social Media",
        icon="fab fa-facebook",
        regex=r"(^|\.)(facebook\.com|fbcdn\.net|fb\.com|messenger\.com)$",
    ),
    _build_service(
        service_id="instagram",
        name="Instagram",
        category="Social Media",
        icon="fab fa-instagram",
        regex=r"(^|\.)(instagram\.com|cdninstagram\.com|ig\.me)$",
    ),
    _build_service(
        service_id="x",
        name="X / Twitter",
        category="Social Media",
        icon="fab fa-x-twitter",
        regex=r"(^|\.)(x\.com|twitter\.com|twimg\.com|t\.co)$",
    ),
    _build_service(
        service_id="snapchat",
        name="Snapchat",
        category="Social Media",
        icon="fab fa-snapchat",
        regex=r"(^|\.)(snapchat\.com|sc-cdn\.net|snap-dev\.net|snapkit\.co)$",
    ),
    _build_service(
        service_id="tiktok",
        name="TikTok",
        category="Social Media",
        icon="fab fa-tiktok",
        regex=r"(^|\.)(tiktok\.com|tiktokcdn\.com|tiktokv\.com|musical\.ly)$",
    ),
    _build_service(
        service_id="reddit",
        name="Reddit",
        category="Social Media",
        icon="fab fa-reddit",
        regex=r"(^|\.)(reddit\.com|redd\.it|redditmedia\.com|redditstatic\.com)$",
    ),
    _build_service(
        service_id="pinterest",
        name="Pinterest",
        category="Social Media",
        icon="fab fa-pinterest",
        regex=r"(^|\.)(pinterest\.com|pinimg\.com|pin\.it)$",
    ),
    # Video / Streaming (3)
    _build_service(
        service_id="youtube",
        name="YouTube",
        category="Video / Streaming",
        icon="fab fa-youtube",
        regex=r"(^|\.)(youtube\.com|youtu\.be|googlevideo\.com|ytimg\.com)$",
    ),
    _build_service(
        service_id="twitch",
        name="Twitch",
        category="Video / Streaming",
        icon="fab fa-twitch",
        regex=r"(^|\.)(twitch\.tv|ttvnw\.net|jtvnw\.net)$",
    ),
    _build_service(
        service_id="netflix",
        name="Netflix",
        category="Video / Streaming",
        icon="fas fa-film",
        regex=r"(^|\.)(netflix\.com|nflxvideo\.net|nflximg\.net|nflxso\.net)$",
    ),
    # Messaging (3)
    _build_service(
        service_id="whatsapp",
        name="WhatsApp",
        category="Messaging",
        icon="fab fa-whatsapp",
        regex=r"(^|\.)(whatsapp\.com|whatsapp\.net)$",
    ),
    _build_service(
        service_id="telegram",
        name="Telegram",
        category="Messaging",
        icon="fab fa-telegram",
        regex=r"(^|\.)(telegram\.org|telegram\.me|t\.me)$",
    ),
    _build_service(
        service_id="discord",
        name="Discord",
        category="Messaging",
        icon="fab fa-discord",
        regex=r"(^|\.)(discord\.com|discord\.gg|discordapp\.com|discordapp\.net)$",
    ),
    # Gaming (4)
    _build_service(
        service_id="playstation",
        name="PlayStation",
        category="Gaming",
        icon="fab fa-playstation",
        regex=r"(^|\.)(playstation\.com|playstation\.net|sonyentertainmentnetwork\.com)$",
    ),
    _build_service(
        service_id="xbox",
        name="Xbox",
        category="Gaming",
        icon="fab fa-xbox",
        regex=r"(^|\.)(xbox\.com|xboxlive\.com)$",
    ),
    _build_service(
        service_id="roblox",
        name="Roblox",
        category="Gaming",
        icon="fas fa-gamepad",
        regex=r"(^|\.)(roblox\.com|rbxcdn\.com)$",
    ),
    _build_service(
        service_id="steam",
        name="Steam",
        category="Gaming",
        icon="fab fa-steam",
        regex=r"(^|\.)(steampowered\.com|steamcommunity\.com|steamstatic\.com|steamcontent\.com)$",
    ),
)

_SERVICES_BY_ID: dict[str, ServiceDefinition] = {
    service.id: service for service in _CATALOG
}


def list_services() -> tuple[ServiceDefinition, ...]:
    """Return all curated services in deterministic category order."""
    return _CATALOG


def get_service(service_id: Any) -> ServiceDefinition | None:
    """Return the curated ServiceDefinition for an exact service_id, or None."""
    if not isinstance(service_id, str):
        return None
    return _SERVICES_BY_ID.get(service_id)


def is_managed_comment(comment: Any, service_id: str) -> bool:
    """Return True iff comment bears the exact managed tag for a curated service_id."""
    if not isinstance(comment, str) or not isinstance(service_id, str):
        return False
    if service_id not in _SERVICES_BY_ID:
        return False
    return managed_comment_tag(service_id) in comment


def extract_managed_service_ids(comment: Any) -> tuple[str, ...]:
    """Extract all curated service IDs tagged in a Pi-hole rule comment."""
    if not isinstance(comment, str) or "[service:" not in comment:
        return ()
    seen: list[str] = []
    for match in _MANAGED_TAG_PATTERN.findall(comment):
        if match in _SERVICES_BY_ID and match not in seen:
            seen.append(match)
    return tuple(seen)
