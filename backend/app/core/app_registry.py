"""Declarative registry of controllable network applications (`FB-P20-001`).

Adding a new controllable application requires adding one `ControllableAppSpec`
entry to `CONTROLLABLE_APP_REGISTRY` (plus corresponding OPNsense LAN `Reject`
rule(s) if enforcing firewall blocking via least-privilege aliases).
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from weakref import WeakKeyDictionary

_SAFE_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")
_POLICY_RECONCILE_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    WeakKeyDictionary()
)


def get_policy_reconcile_lock() -> asyncio.Lock:
    """Return a per-event-loop `asyncio.Lock` serializing policy & timer mutations.

    Prevents background 60s reconciler ticks from racing with interactive timer start/cancel
    or app-toggle mutations against OPNsense firewall aliases (`BUG-P20-003`).
    """
    loop = asyncio.get_running_loop()
    lock = _POLICY_RECONCILE_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _POLICY_RECONCILE_LOCKS[loop] = lock
    return lock


@dataclass(frozen=True)
class ControllableAppSpec:
    """Declarative metadata for a controllable & time-trackable application."""

    app_key: str
    display_name: str
    show_global_quick_toggle: bool
    devices_alias: str
    domains_alias: str
    asns_alias: str | None = None
    default_domains: tuple[str, ...] = ()
    allowed_domain_suffixes: tuple[str, ...] = ()
    default_asns: tuple[str, ...] = ()
    harvest_observed_domains: bool = True
    es_registered_domains: tuple[str, ...] = ()
    es_active_domains: tuple[str, ...] = ()
    es_noise_domains: tuple[str, ...] = ()
    es_asns: tuple[int, ...] = ()
    min_slot_docs: int = 5


YOUTUBE_APP_SPEC = ControllableAppSpec(
    app_key="youtube",
    display_name="YouTube",
    show_global_quick_toggle=True,
    devices_alias="gateway_youtube_blocked_devices",
    domains_alias="gateway_youtube_domains",
    asns_alias=None,
    default_domains=(
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "kids.youtube.com",
        "tv.youtube.com",
        "s.youtube.com",
        "youtu.be",
        "googlevideo.com",
        "redirector.googlevideo.com",
        "manifest.googlevideo.com",
        "ytimg.com",
        "i.ytimg.com",
        "s.ytimg.com",
        "i9.ytimg.com",
        "yt3.ggpht.com",
        "yt4.ggpht.com",
        "yt3.googleusercontent.com",
        "youtube.googleapis.com",
        "youtubei.googleapis.com",
        "youtube-nocookie.com",
        "www.youtube-nocookie.com",
        "wide-youtube.l.google.com",
        "youtube-ui.l.google.com",
    ),
    allowed_domain_suffixes=(
        "youtube.com",
        "youtu.be",
        "googlevideo.com",
        "ytimg.com",
        "ggpht.com",
        "youtube-nocookie.com",
        "youtube.googleapis.com",
        "youtubei.googleapis.com",
        "yt3.googleusercontent.com",
        "wide-youtube.l.google.com",
        "youtube-ui.l.google.com",
    ),
    default_asns=(),
    harvest_observed_domains=True,
    es_registered_domains=(
        "googlevideo.com",
        "youtube.com",
        "ytimg.com",
        "ggpht.com",
        "youtu.be",
        "youtube-nocookie.com",
    ),
    es_active_domains=(
        "youtubei.googleapis.com",
        "www.youtube.com",
        "m.youtube.com",
    ),
    es_noise_domains=(
        "googlevideo.com",
        "youtube-nocookie.com",
        "youtubei.googleapis.com",
        "accounts.youtube.com",
        "youtube.googleapis.com",
    ),
    es_asns=(),
    min_slot_docs=5,
)

ROBLOX_APP_SPEC = ControllableAppSpec(
    app_key="roblox",
    display_name="Roblox",
    show_global_quick_toggle=False,
    devices_alias="gateway_roblox_blocked_devices",
    domains_alias="gateway_roblox_domains",
    asns_alias="gateway_roblox_asns",
    default_domains=(
        "roblox.com",
        "www.roblox.com",
        "apis.roblox.com",
        "assetdelivery.roblox.com",
        "contentdelivery.roblox.com",
        "gamejoin.roblox.com",
        "games.roblox.com",
        "voice.roblox.com",
        "thumbnails.roblox.com",
        "friends.roblox.com",
        "economy.roblox.com",
        "groups.roblox.com",
        "users.roblox.com",
        "avatar.roblox.com",
        "clientsettingscdn.roblox.com",
        "clientsettings.roblox.com",
        "realtime-signalr.roblox.com",
        "rbxcdn.com",
        "fts.rbxcdn.com",
        "tr.rbxcdn.com",
        "ftsak.rbxcdn.com",
        "rbxinfra.com",
        "rbxinfra.net",
        "robloxlabs.com",
    ),
    allowed_domain_suffixes=(
        "roblox.com",
        "rbxcdn.com",
        "rbxinfra.com",
        "rbxinfra.net",
        "robloxlabs.com",
        "rbx.com",
    ),
    default_asns=("22697",),
    harvest_observed_domains=True,
    es_registered_domains=(
        "roblox.com",
        "rbxcdn.com",
        "rbxinfra.com",
        "rbxinfra.net",
        "robloxlabs.com",
    ),
    es_active_domains=(
        "gamejoin.roblox.com",
        "assetdelivery.roblox.com",
        "contentdelivery.roblox.com",
        "voice.roblox.com",
        "thumbnails.roblox.com",
        "games.roblox.com",
    ),
    es_noise_domains=(
        "clientsettingscdn.roblox.com",
        "clientsettings.roblox.com",
        "ecsv2.roblox.com",
        "tracing.roblox.com",
        "ephemeralcounters.api.roblox.com",
        "notifications.roblox.com",
        "lms.roblox.com",
        "realtime-signalr.roblox.com",
        "apis.roblox.com",
    ),
    es_asns=(22697,),
    min_slot_docs=5,
)

CONTROLLABLE_APP_REGISTRY: dict[str, ControllableAppSpec] = {
    YOUTUBE_APP_SPEC.app_key: YOUTUBE_APP_SPEC,
    ROBLOX_APP_SPEC.app_key: ROBLOX_APP_SPEC,
}


def is_controllable_app_key(app_key: str | None) -> bool:
    """Return True when `app_key` matches a registered controllable app."""
    if not isinstance(app_key, str):
        return False
    return app_key.strip().lower() in CONTROLLABLE_APP_REGISTRY


def get_controllable_app(app_key: str) -> ControllableAppSpec:
    """Return the `ControllableAppSpec` for `app_key`, raising `ValueError` if unknown."""
    if not isinstance(app_key, str):
        raise ValueError("app_key must be a string.")
    cleaned = app_key.strip().lower()
    spec = CONTROLLABLE_APP_REGISTRY.get(cleaned)
    if spec is None:
        allowed = ", ".join(sorted(CONTROLLABLE_APP_REGISTRY))
        raise ValueError(
            f"Unsupported controllable app '{app_key}'. Allowed: {allowed}."
        )
    return spec


def list_controllable_apps() -> list[ControllableAppSpec]:
    """Return all registered controllable apps in declaration order."""
    return list(CONTROLLABLE_APP_REGISTRY.values())


def list_non_global_controllable_apps() -> list[ControllableAppSpec]:
    """Return registered controllable apps scoped to Group/Profile policies."""
    return [
        spec
        for spec in CONTROLLABLE_APP_REGISTRY.values()
        if not spec.show_global_quick_toggle
    ]


def validate_app_alias_domain(
    spec: ControllableAppSpec, raw_domain: str
) -> str | None:
    """Return normalized hostname if valid for `spec.domains_alias`, else None."""
    host = str(raw_domain or "").strip().lower().rstrip(".")
    if not host or "." not in host or ".." in host or len(host) > 253:
        return None
    if not _SAFE_HOSTNAME_RE.match(host):
        return None
    if not any(
        host == suffix or host.endswith(f".{suffix}")
        for suffix in spec.allowed_domain_suffixes
    ):
        return None
    return host


def normalize_app_alias_domains(
    spec: ControllableAppSpec,
    extra_domains: list[str] | tuple[str, ...] | None = None,
    *,
    max_items: int = 1000,
) -> list[str]:
    """Merge default & observed domains for `spec` and validate hostnames."""
    raw_candidates: list[str] = list(spec.default_domains)
    if extra_domains:
        raw_candidates.extend(extra_domains)

    normalized: list[str] = []
    seen: set[str] = set()
    cap = max(1, max_items)
    for raw in raw_candidates:
        host = validate_app_alias_domain(spec, raw)
        if host and host not in seen:
            seen.add(host)
            normalized.append(host)
            if len(normalized) >= cap:
                break
    return normalized


def plan_app_domains_alias_sync(
    spec: ControllableAppSpec,
    existing_entries: list[str],
    desired_domains: list[str],
    *,
    max_items: int = 1000,
) -> tuple[list[str], list[str], list[str]]:
    """Compute `(merged_domains, missing_domains, removed_entries)` for `spec.domains_alias`.

    Scrubs non-domain / raw IP / sinkhole (`0.0.0.0`) entries from OPNsense config while keeping
    all valid hostnames matching `spec.allowed_domain_suffixes` and appending newly observed ones.
    """
    valid_existing: list[str] = []
    valid_existing_set: set[str] = set()
    removed_entries: list[str] = []

    for raw in existing_entries:
        validated = validate_app_alias_domain(spec, raw)
        if validated is None:
            cleaned = str(raw or "").strip()
            if cleaned:
                removed_entries.append(cleaned)
            continue
        if validated not in valid_existing_set:
            valid_existing.append(validated)
            valid_existing_set.add(validated)

    missing_domains: list[str] = []
    merged_domains = list(valid_existing)
    merged_set = set(valid_existing_set)
    cap = max(1, max_items)

    for raw in desired_domains:
        validated = validate_app_alias_domain(spec, raw)
        if not validated or validated in merged_set:
            continue
        if len(merged_domains) >= cap:
            break
        merged_domains.append(validated)
        merged_set.add(validated)
        missing_domains.append(validated)

    return merged_domains[:cap], missing_domains, removed_entries
