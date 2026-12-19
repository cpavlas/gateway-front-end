"""Async OPNsense 26.7.7-amd64 REST API client (httpx)."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import ssl
import time
from contextlib import suppress
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from app.config import Settings
from app.core.app_registry import (
    ControllableAppSpec,
    normalize_app_alias_domains,
    plan_app_domains_alias_sync,
)

WELL_KNOWN_PORT_DESCRIPTIONS: dict[int, str] = {
    22: "SSH Server",
    80: "HTTP Web Server",
    443: "HTTPS Reverse Proxy",
    500: "IKEv2 / IPsec VPN",
    1194: "OpenVPN Server",
    3389: "Remote Desktop (RDP)",
    8080: "HTTP Alternate",
    8443: "HTTPS Alternate",
    25565: "Minecraft Server",
    32400: "Plex Media Server",
    51820: "WireGuard VPN",
}

YOUTUBE_BLOCK_DOMAINS: tuple[str, ...] = (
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
)

YOUTUBE_ALLOWED_DOMAIN_SUFFIXES: tuple[str, ...] = (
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
)
_SAFE_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")


def validate_youtube_alias_domain(raw_domain: str) -> str | None:
    """Return normalized hostname if valid for `gateway_youtube_domains`, else None."""
    host = str(raw_domain or "").strip().lower().rstrip(".")
    if not host or "." not in host or ".." in host or len(host) > 253:
        return None
    if not _SAFE_HOSTNAME_RE.match(host):
        return None
    if not any(
        host == suffix or host.endswith(f".{suffix}")
        for suffix in YOUTUBE_ALLOWED_DOMAIN_SUFFIXES
    ):
        return None
    return host


def is_global_public_ipv4(raw_ip: str) -> str | None:
    """Return canonical IPv4 string only if it is a globally routable public IP."""
    try:
        addr = ipaddress.IPv4Address(str(raw_ip or "").strip())
    except ValueError:
        return None
    if not addr.is_global:
        return None
    return str(addr)


def plan_youtube_domains_alias_sync(
    existing_entries: list[str],
    desired_domains: list[str],
    *,
    max_items: int = 1000,
) -> tuple[list[str], list[str], list[str]]:
    """Compute `(merged_domains, missing_domains, removed_entries)` for `gateway_youtube_domains`.

    Scrubs non-domain / raw IP / sinkhole (`0.0.0.0`) entries from OPNsense config while keeping
    all valid YouTube/GoogleVideo hostnames and appending newly observed ones.
    """
    valid_existing: list[str] = []
    valid_existing_set: set[str] = set()
    removed_entries: list[str] = []

    for raw in existing_entries:
        validated = validate_youtube_alias_domain(raw)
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
        validated = validate_youtube_alias_domain(raw)
        if not validated or validated in merged_set:
            continue
        if len(merged_domains) >= cap:
            break
        merged_domains.append(validated)
        merged_set.add(validated)
        missing_domains.append(validated)

    return merged_domains[:cap], missing_domains, removed_entries


def normalize_youtube_alias_domains(
    extra_domains: list[str] | tuple[str, ...] | None = None,
    *,
    max_items: int = 1000,
) -> list[str]:
    """Merge default & observed YouTube/GoogleVideo domains and validate hostnames."""
    raw_candidates: list[str] = list(YOUTUBE_BLOCK_DOMAINS)
    if extra_domains:
        raw_candidates.extend(extra_domains)

    normalized: list[str] = []
    seen: set[str] = set()
    for raw in raw_candidates:
        host = validate_youtube_alias_domain(raw)
        if host and host not in seen:
            seen.add(host)
            normalized.append(host)
            if len(normalized) >= max(1, max_items):
                break
    return normalized


def _build_alias_set_item_payload(
    alias_dict: dict[str, Any],
    alias_name: str,
    content_lines: list[str],
    *,
    default_type: str = "host",
    default_description: str = "Managed by Gateway Front-End Container",
) -> dict[str, Any]:
    """Construct a standard OPNsense MVC `/api/firewall/alias/set_item/{uuid}` payload."""
    return {
        "alias": {
            "enabled": str(alias_dict.get("enabled", "1")),
            "name": str(alias_dict.get("name", alias_name)),
            "type": _extract_selected_option(
                alias_dict.get("type"), default=default_type
            ),
            "proto": _extract_selected_option(alias_dict.get("proto"), default=""),
            "interface": _extract_selected_option(
                alias_dict.get("interface"), default=""
            ),
            "counters": str(alias_dict.get("counters", "1")),
            "updatefreq": str(alias_dict.get("updatefreq", "")),
            "content": "\n".join(content_lines),
            "description": str(alias_dict.get("description", default_description)),
        }
    }


def validate_ipv4_address(ip: str) -> str:
    """Validate that `ip` is a single canonical IPv4 address (no CIDR, wildcards, or IPv6)."""
    if not isinstance(ip, str):
        raise ValueError("IPv4 address must be a string.")
    cleaned = ip.strip()
    try:
        addr = ipaddress.IPv4Address(cleaned)
    except ValueError as exc:
        raise ValueError(f"Invalid IPv4 address: '{ip}'") from exc
    if addr.is_unspecified or str(addr) == "255.255.255.255":
        raise ValueError(f"Refusing wildcard/broadcast IPv4 address: '{ip}'")
    return str(addr)


def _extract_selected_option(field_val: Any, default: str = "") -> str:
    """Extract the selected key(s) from an OPNsense MVC option dictionary."""
    if isinstance(field_val, str):
        return field_val
    if isinstance(field_val, dict):
        selected = [
            str(key)
            for key, meta in field_val.items()
            if key and isinstance(meta, dict) and int(meta.get("selected", 0)) == 1
        ]
        return ",".join(selected) if selected else default
    return default


class ServiceHealthStatus(BaseModel):
    """Standardized health check status for an external or local dependency."""

    service: str
    status: Literal["healthy", "degraded", "unhealthy"]
    latency_ms: float
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class OPNsenseClientError(Exception):
    """Raised when an OPNsense API request fails."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


DEFAULT_OPNSENSE_VERSION_FALLBACK = "26.7.7"


def extract_opnsense_version(
    payload: Any, fallback: str = DEFAULT_OPNSENSE_VERSION_FALLBACK
) -> str:
    """Extract a clean OPNsense version string from firmware/system JSON payloads."""
    if not isinstance(payload, dict):
        return fallback
    candidates: list[Any] = [
        payload.get("product_version"),
        payload.get("version"),
        payload.get("product", {}).get("product_version")
        if isinstance(payload.get("product"), dict)
        else None,
    ]
    for raw in candidates:
        if isinstance(raw, str):
            cleaned = raw.strip()
            if not cleaned:
                continue
            cleaned = cleaned.replace("OPNsense", "").strip()
            if "-" in cleaned:
                cleaned = cleaned.split("-", 1)[0].strip()
            if cleaned:
                return cleaned
    return fallback


class OPNsenseClient:
    """Async client for OPNsense 26.7.7-amd64 MVC endpoints."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._base_url = settings.opnsense_base_url
        self._alias_name = settings.opnsense_block_alias
        self._youtube_block_alias = getattr(
            settings, "opnsense_youtube_block_alias", "gateway_youtube_blocked_devices"
        )
        self._youtube_domains_alias = getattr(
            settings, "opnsense_youtube_domains_alias", "gateway_youtube_domains"
        )
        self._custom_domains_alias = getattr(
            settings,
            "opnsense_custom_domains_alias",
            "gateway_custom_blocked_domains",
        )
        self._custom_asns_alias = getattr(
            settings,
            "opnsense_custom_asns_alias",
            "gateway_custom_blocked_asns",
        )
        self._custom_devices_alias = getattr(
            settings,
            "opnsense_custom_devices_alias",
            "gateway_custom_blocked_devices",
        )
        self._wan_block_alias = getattr(
            settings,
            "opnsense_wan_block_alias",
            "gateway_wan_blocked_ips",
        )
        self._auth = (
            settings.opnsense_api_key.get_secret_value(),
            settings.opnsense_api_secret.get_secret_value(),
        )
        self._timeout = settings.opnsense_timeout_seconds
        self._verify: bool | ssl.SSLContext = self._build_ssl_verify(settings)

    @staticmethod
    def _build_ssl_verify(settings: Settings) -> bool | ssl.SSLContext:
        if not settings.opnsense_verify_ssl:
            return False
        if settings.opnsense_ca_cert_path.strip():
            return ssl.create_default_context(cafile=settings.opnsense_ca_cert_path.strip())
        return True

    def _create_http_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._base_url,
            auth=self._auth,
            verify=self._verify,
            timeout=self._timeout,
            headers={"Accept": "application/json"},
        )

    async def get_arp_table(self) -> list[dict[str, Any]]:
        """Fetch live ARP entries via OPNsense 26.7 /api/diagnostics/interface/get_arp."""
        async with self._create_http_client() as client:
            resp = await client.get("/api/diagnostics/interface/get_arp")
            self._raise_for_status(resp, "get_arp")
            payload = resp.json()
            if isinstance(payload, list):
                return payload
            if isinstance(payload, dict):
                rows = payload.get("rows") or payload.get("arp") or []
                if isinstance(rows, list):
                    return rows
            return []

    async def get_dnsmasq_leases(self) -> list[dict[str, Any]]:
        """Fetch Dnsmasq DHCP leases via /api/dnsmasq/leases/search."""
        async with self._create_http_client() as client:
            resp = await client.get("/api/dnsmasq/leases/search")
            self._raise_for_status(resp, "dnsmasq/leases/search")
            payload = resp.json()
            if isinstance(payload, dict):
                rows = payload.get("rows") or payload.get("leases") or []
                if isinstance(rows, list):
                    return rows
            if isinstance(payload, list):
                return payload
            return []

    async def list_blocked_alias_ips(self, alias_name: str | None = None) -> list[str]:
        """List IP addresses currently present in the target OPNsense firewall alias.

        Attempts runtime `/api/firewall/alias_util/list/{alias}` first; if the API key only has
        `Firewall: Aliases` (`api/firewall/alias/*`) and not `page-diagnostics-table`, falls back
        to `/api/firewall/alias/get_alias_uuid/{alias}` + `/api/firewall/alias/get_item/{uuid}`.
        """
        target_alias = alias_name or self._alias_name
        async with self._create_http_client() as client:
            resp = await client.get(f"/api/firewall/alias_util/list/{target_alias}")
            if resp.status_code == 403:
                return await self._list_alias_ips_via_config_api(client, target_alias)
            self._raise_for_status(resp, f"alias_util/list/{target_alias}")
            payload = resp.json()
            if isinstance(payload, dict):
                rows = payload.get("rows") or []
                extracted: list[str] = []
                for row in rows:
                    if isinstance(row, dict) and "ip" in row:
                        extracted.append(str(row["ip"]))
                    elif isinstance(row, str):
                        extracted.append(row)
                return extracted
            if isinstance(payload, list):
                return [
                    str(item["ip"]) if isinstance(item, dict) and "ip" in item else str(item)
                    for item in payload
                ]
            return []

    async def _get_alias_uuid_and_item(
        self, client: httpx.AsyncClient, target_alias: str
    ) -> tuple[str, dict[str, Any], list[str]]:
        """Fetch `(uuid, alias_dict, current_ips)` via `/api/firewall/alias/*` config endpoints."""
        uuid_resp = await client.get(f"/api/firewall/alias/get_alias_uuid/{target_alias}")
        self._raise_for_status(uuid_resp, f"alias/get_alias_uuid/{target_alias}")
        uuid_payload = uuid_resp.json()
        uuid = uuid_payload.get("uuid") if isinstance(uuid_payload, dict) else None
        if not uuid:
            raise OPNsenseClientError(
                f"OPNsense alias '{target_alias}' does not exist in Firewall -> Aliases.",
                status_code=404,
            )

        item_resp = await client.get(f"/api/firewall/alias/get_item/{uuid}")
        self._raise_for_status(item_resp, f"alias/get_item/{uuid}")
        item_payload = item_resp.json()
        alias_dict = (
            item_payload.get("alias", {}) if isinstance(item_payload, dict) else {}
        )
        content = alias_dict.get("content", {})
        current_ips: list[str] = []
        if isinstance(content, dict):
            for key, meta in content.items():
                if key and isinstance(meta, dict) and int(meta.get("selected", 0)) == 1:
                    current_ips.append(str(key))
        elif isinstance(content, str):
            current_ips = [line.strip() for line in content.splitlines() if line.strip()]

        return str(uuid), alias_dict, current_ips

    async def _list_alias_ips_via_config_api(
        self, client: httpx.AsyncClient, target_alias: str
    ) -> list[str]:
        """Fallback reader using `/api/firewall/alias/get_alias_uuid` and `get_item`."""
        _uuid, _alias_dict, current_ips = await self._get_alias_uuid_and_item(
            client, target_alias
        )
        return current_ips

    async def _mutate_alias_ips_via_config_api(
        self,
        client: httpx.AsyncClient,
        target_alias: str,
        *,
        add_ip: str | None = None,
        remove_ip: str | None = None,
    ) -> list[str]:
        """Update an OPNsense alias via `get_item` -> `set_item` -> `reconfigure` (Update 2B)."""
        uuid, alias_dict, current_ips = await self._get_alias_uuid_and_item(
            client, target_alias
        )
        updated_ips = list(dict.fromkeys(current_ips))
        if add_ip and add_ip not in updated_ips:
            updated_ips.append(add_ip)
        if remove_ip and remove_ip in updated_ips:
            updated_ips = [item for item in updated_ips if item != remove_ip]

        set_payload = _build_alias_set_item_payload(
            alias_dict,
            target_alias,
            updated_ips,
            default_type="host",
            default_description="Managed by Gateway Front-End Container",
        )
        set_resp = await client.post(
            f"/api/firewall/alias/set_item/{uuid}", json=set_payload
        )
        self._raise_for_status(set_resp, f"alias/set_item/{uuid}")
        set_data = set_resp.json()
        if isinstance(set_data, dict) and set_data.get("result") not in (
            None,
            "saved",
            "ok",
        ):
            raise OPNsenseClientError(
                f"OPNsense alias set_item rejected update: {set_data}",
                status_code=400,
            )

        reconf_resp = await client.post("/api/firewall/alias/reconfigure", json={})
        self._raise_for_status(reconf_resp, "alias/reconfigure")
        return updated_ips

    async def add_ip_to_block_alias(
        self, ip: str, alias_name: str | None = None
    ) -> list[str]:
        """Add an IPv4 address to the OPNsense block alias (with 403 config API fallback)."""
        valid_ip = validate_ipv4_address(ip)
        target_alias = alias_name or self._alias_name
        async with self._create_http_client() as client:
            resp = await client.post(
                f"/api/firewall/alias_util/add/{target_alias}",
                json={"address": valid_ip},
            )
            if resp.status_code == 403:
                return await self._mutate_alias_ips_via_config_api(
                    client, target_alias, add_ip=valid_ip
                )
            self._raise_for_status(resp, f"alias_util/add/{target_alias}")
        return await self.list_blocked_alias_ips(target_alias)

    async def remove_ip_from_block_alias(
        self, ip: str, alias_name: str | None = None
    ) -> list[str]:
        """Remove an IPv4 address from the OPNsense block alias (with 403 config API fallback)."""
        valid_ip = validate_ipv4_address(ip)
        target_alias = alias_name or self._alias_name
        async with self._create_http_client() as client:
            resp = await client.post(
                f"/api/firewall/alias_util/delete/{target_alias}",
                json={"address": valid_ip},
            )
            if resp.status_code == 403:
                return await self._mutate_alias_ips_via_config_api(
                    client, target_alias, remove_ip=valid_ip
                )
            self._raise_for_status(resp, f"alias_util/delete/{target_alias}")
        return await self.list_blocked_alias_ips(target_alias)

    async def kill_states_for_ip(self, ip: str) -> dict[str, Any]:
        """Sever active firewall states for a single validated IPv4 address."""
        valid_ip = validate_ipv4_address(ip)
        async with self._create_http_client() as client:
            resp = await client.post(
                "/api/diagnostics/firewall/kill_states",
                json={"filter": valid_ip},
            )
            self._raise_for_status(resp, "diagnostics/firewall/kill_states")
            data = resp.json()
            return data if isinstance(data, dict) else {"result": "ok"}

    async def ensure_youtube_aliases_exist(self) -> dict[str, Any]:
        """Ensure `gateway_youtube_domains` and `gateway_youtube_blocked_devices` exist."""
        created_aliases: list[str] = []
        async with self._create_http_client() as client:
            for alias_name, content, description in (
                (
                    self._youtube_domains_alias,
                    "\n".join(YOUTUBE_BLOCK_DOMAINS),
                    "YouTube destination domains managed by Gateway Controller",
                ),
                (
                    self._youtube_block_alias,
                    "",
                    "YouTube blocked client IPs managed by Gateway Controller",
                ),
            ):
                uuid_resp = await client.get(
                    f"/api/firewall/alias/get_alias_uuid/{alias_name}"
                )
                uuid_val: str | None = None
                if uuid_resp.status_code == 200:
                    payload = uuid_resp.json()
                    if isinstance(payload, dict) and payload.get("uuid"):
                        uuid_val = str(payload["uuid"])
                if not uuid_val:
                    add_resp = await client.post(
                        "/api/firewall/alias/add_item",
                        json={
                            "alias": {
                                "enabled": "1",
                                "name": alias_name,
                                "type": "host",
                                "content": content,
                                "description": description,
                            }
                        },
                    )
                    self._raise_for_status(add_resp, f"alias/add_item/{alias_name}")
                    created_aliases.append(alias_name)
                elif alias_name == self._youtube_domains_alias:
                    _u, alias_dict, existing_domains = await self._get_alias_uuid_and_item(
                        client, alias_name
                    )
                    missing = [d for d in YOUTUBE_BLOCK_DOMAINS if d not in existing_domains]
                    if missing:
                        merged_domains = list(
                            dict.fromkeys([*existing_domains, *YOUTUBE_BLOCK_DOMAINS])
                        )
                        upd_resp = await client.post(
                            f"/api/firewall/alias/set_item/{uuid_val}",
                            json=_build_alias_set_item_payload(
                                alias_dict,
                                alias_name,
                                merged_domains,
                                default_type="host",
                                default_description=description,
                            ),
                        )
                        self._raise_for_status(upd_resp, f"alias/set_item/{uuid_val}")
                        created_aliases.append(alias_name)
            if created_aliases:
                reconf_resp = await client.post(
                    "/api/firewall/alias/reconfigure", json={}
                )
                self._raise_for_status(reconf_resp, "alias/reconfigure")
        return {
            "youtube_block_alias": self._youtube_block_alias,
            "youtube_domains_alias": self._youtube_domains_alias,
            "created_aliases": created_aliases,
        }

    async def sync_youtube_domains_alias(
        self,
        extra_domains: list[str] | None = None,
        *,
        resolve_runtime_ips: bool = True,
    ) -> dict[str, Any]:
        """Merge observed `*.googlevideo.com` & YouTube hostnames into `gateway_youtube_domains`."""
        desired_domains = normalize_youtube_alias_domains(extra_domains, max_items=1000)
        added_ips: set[str] = set()
        missing_domains: list[str] = []
        removed_entries: list[str] = []
        merged_domains: list[str] = []

        async with self._create_http_client() as client:
            uuid_resp = await client.get(
                f"/api/firewall/alias/get_alias_uuid/{self._youtube_domains_alias}"
            )
            uuid_val: str | None = None
            if uuid_resp.status_code == 200:
                payload = uuid_resp.json()
                if isinstance(payload, dict) and payload.get("uuid"):
                    uuid_val = str(payload["uuid"])
            if not uuid_val:
                await self.ensure_youtube_aliases_exist()
            uuid_val, alias_dict, existing_entries = await self._get_alias_uuid_and_item(
                client, self._youtube_domains_alias
            )
            merged_domains, missing_domains, removed_entries = (
                plan_youtube_domains_alias_sync(
                    existing_entries, desired_domains, max_items=1000
                )
            )
            if missing_domains or removed_entries:
                upd_resp = await client.post(
                    f"/api/firewall/alias/set_item/{uuid_val}",
                    json=_build_alias_set_item_payload(
                        alias_dict,
                        self._youtube_domains_alias,
                        merged_domains,
                        default_type="host",
                        default_description=(
                            "YouTube destination domains managed by Gateway Controller"
                        ),
                    ),
                )
                self._raise_for_status(upd_resp, f"alias/set_item/{uuid_val}")
                reconf_resp = await client.post(
                    "/api/firewall/alias/reconfigure", json={}
                )
                self._raise_for_status(reconf_resp, "alias/reconfigure")

            if (
                missing_domains
                and resolve_runtime_ips
                and getattr(self._settings, "app_env", "") != "testing"
            ):
                sem = asyncio.Semaphore(25)

                async def _resolve_host(hostname: str) -> list[str]:
                    async with sem:
                        try:
                            infos = await asyncio.to_thread(
                                socket.getaddrinfo, hostname, 443, socket.AF_INET
                            )
                            return [str(info[4][0]) for info in infos if info[4]]
                        except Exception:
                            return []

                resolved_lists = await asyncio.gather(
                    *[_resolve_host(h) for h in missing_domains]
                )
                for ip_list in resolved_lists:
                    for raw_ip in ip_list:
                        public_ip = is_global_public_ipv4(raw_ip)
                        if public_ip:
                            added_ips.add(public_ip)
                for resolved_ip in sorted(added_ips):
                    with suppress(Exception):
                        await client.post(
                            f"/api/firewall/alias_util/add/{self._youtube_domains_alias}",
                            json={"address": resolved_ip},
                        )

        return {
            "youtube_domains_alias": self._youtube_domains_alias,
            "added_domains": missing_domains,
            "removed_entries": removed_entries,
            "added_ips": sorted(added_ips),
            "total_domains": len(merged_domains),
        }

    async def list_youtube_blocked_ips(self) -> list[str]:
        """List IPv4 addresses currently in `gateway_youtube_blocked_devices`."""
        try:
            return await self.list_blocked_alias_ips(self._youtube_block_alias)
        except OPNsenseClientError as exc:
            if exc.status_code in (400, 404):
                return []
            raise

    async def add_ip_to_youtube_block_alias(self, ip: str) -> list[str]:
        """Add an IPv4 address to `gateway_youtube_blocked_devices` and sever active states."""
        valid_ip = validate_ipv4_address(ip)
        try:
            ips = await self.add_ip_to_block_alias(
                valid_ip, alias_name=self._youtube_block_alias
            )
        except OPNsenseClientError as exc:
            if exc.status_code in (400, 404):
                await self.ensure_youtube_aliases_exist()
                ips = await self.add_ip_to_block_alias(
                    valid_ip, alias_name=self._youtube_block_alias
                )
            else:
                raise
        with suppress(Exception):
            await self.kill_states_for_ip(valid_ip)
        return ips

    async def remove_ip_from_youtube_block_alias(self, ip: str) -> list[str]:
        """Remove an IPv4 address from `gateway_youtube_blocked_devices`."""
        valid_ip = validate_ipv4_address(ip)
        try:
            return await self.remove_ip_from_block_alias(
                valid_ip, alias_name=self._youtube_block_alias
            )
        except OPNsenseClientError as exc:
            if exc.status_code in (400, 404):
                return []
            raise

    async def ensure_app_block_aliases_exist(
        self, spec: ControllableAppSpec
    ) -> dict[str, Any]:
        """Ensure per-app OPNsense aliases exist (`devices`, `domains`, optional `asns`)."""
        created_aliases: list[str] = []
        alias_defs: list[tuple[str, str, str, str]] = [
            (
                spec.devices_alias,
                "host",
                "",
                f"{spec.display_name}-blocked LAN devices managed by Gateway Controller",
            ),
            (
                spec.domains_alias,
                "host",
                "\n".join(normalize_app_alias_domains(spec, max_items=1000)),
                f"{spec.display_name} destination domains managed by Gateway Controller",
            ),
        ]
        if spec.asns_alias:
            asn_lines = [
                a.strip().upper().lstrip("AS")
                for a in spec.default_asns
                if a.strip()
            ]
            alias_defs.append(
                (
                    spec.asns_alias,
                    "asn",
                    "\n".join(asn_lines),
                    f"{spec.display_name} destination ASNs managed by Gateway Controller",
                )
            )
        async with self._create_http_client() as client:
            for alias_name, alias_type, content, desc in alias_defs:
                uuid_resp = await client.get(
                    f"/api/firewall/alias/get_alias_uuid/{alias_name}"
                )
                uuid_val: str | None = None
                if uuid_resp.status_code == 200:
                    payload = uuid_resp.json()
                    if isinstance(payload, dict) and payload.get("uuid"):
                        uuid_val = str(payload["uuid"])
                if uuid_val:
                    continue
                items = [line for line in content.splitlines() if line.strip()]
                await self._upsert_alias_contents(
                    client, alias_name, alias_type, items, desc
                )
                created_aliases.append(alias_name)
            if created_aliases:
                reconf_resp = await client.post(
                    "/api/firewall/alias/reconfigure", json={}
                )
                self._raise_for_status(reconf_resp, "alias/reconfigure")
        return {
            "app_key": spec.app_key,
            "devices_alias": spec.devices_alias,
            "domains_alias": spec.domains_alias,
            "asns_alias": spec.asns_alias,
            "created_aliases": created_aliases,
        }

    async def sync_app_domains_alias(
        self,
        spec: ControllableAppSpec,
        extra_domains: list[str] | None = None,
        *,
        resolve_runtime_ips: bool = True,
    ) -> dict[str, Any]:
        """Merge observed hostnames into `spec.domains_alias` and scrub non-domain entries."""
        desired_domains = normalize_app_alias_domains(
            spec, extra_domains, max_items=1000
        )
        added_ips: set[str] = set()
        missing_domains: list[str] = []
        removed_entries: list[str] = []
        merged_domains: list[str] = []

        async with self._create_http_client() as client:
            uuid_resp = await client.get(
                f"/api/firewall/alias/get_alias_uuid/{spec.domains_alias}"
            )
            uuid_val: str | None = None
            if uuid_resp.status_code == 200:
                payload = uuid_resp.json()
                if isinstance(payload, dict) and payload.get("uuid"):
                    uuid_val = str(payload["uuid"])
            if not uuid_val:
                await self.ensure_app_block_aliases_exist(spec)
            uuid_val, alias_dict, existing_entries = await self._get_alias_uuid_and_item(
                client, spec.domains_alias
            )
            merged_domains, missing_domains, removed_entries = (
                plan_app_domains_alias_sync(
                    spec, existing_entries, desired_domains, max_items=1000
                )
            )
            if missing_domains or removed_entries:
                upd_resp = await client.post(
                    f"/api/firewall/alias/set_item/{uuid_val}",
                    json=_build_alias_set_item_payload(
                        alias_dict,
                        spec.domains_alias,
                        merged_domains,
                        default_type="host",
                        default_description=(
                            f"{spec.display_name} destination domains managed by Gateway Controller"
                        ),
                    ),
                )
                self._raise_for_status(upd_resp, f"alias/set_item/{uuid_val}")
                reconf_resp = await client.post(
                    "/api/firewall/alias/reconfigure", json={}
                )
                self._raise_for_status(reconf_resp, "alias/reconfigure")

            if (
                missing_domains
                and resolve_runtime_ips
                and getattr(self._settings, "app_env", "") != "testing"
            ):
                sem = asyncio.Semaphore(25)

                async def _resolve_host(hostname: str) -> list[str]:
                    async with sem:
                        try:
                            infos = await asyncio.to_thread(
                                socket.getaddrinfo, hostname, 443, socket.AF_INET
                            )
                            return [str(info[4][0]) for info in infos if info[4]]
                        except Exception:
                            return []

                resolved_lists = await asyncio.gather(
                    *[_resolve_host(h) for h in missing_domains]
                )
                for ip_list in resolved_lists:
                    for raw_ip in ip_list:
                        public_ip = is_global_public_ipv4(raw_ip)
                        if public_ip:
                            added_ips.add(public_ip)
                for resolved_ip in sorted(added_ips):
                    with suppress(Exception):
                        await client.post(
                            f"/api/firewall/alias_util/add/{spec.domains_alias}",
                            json={"address": resolved_ip},
                        )

        return {
            "app_key": spec.app_key,
            "domains_alias": spec.domains_alias,
            "added_domains": missing_domains,
            "removed_entries": removed_entries,
            "added_ips": sorted(added_ips),
            "total_domains": len(merged_domains),
        }

    async def sync_app_asns_alias(
        self, spec: ControllableAppSpec
    ) -> dict[str, Any]:
        """Ensure `spec.asns_alias` exists and contains all `spec.default_asns`."""
        if not spec.asns_alias or not spec.default_asns:
            return {
                "app_key": spec.app_key,
                "asns_alias": spec.asns_alias,
                "asns": [],
                "updated": False,
            }
        desired = [
            raw.strip().upper().lstrip("AS")
            for raw in spec.default_asns
            if raw.strip().upper().lstrip("AS").isdigit()
        ]
        updated = False
        async with self._create_http_client() as client:
            uuid_resp = await client.get(
                f"/api/firewall/alias/get_alias_uuid/{spec.asns_alias}"
            )
            uuid_val: str | None = None
            if uuid_resp.status_code == 200:
                payload = uuid_resp.json()
                if isinstance(payload, dict) and payload.get("uuid"):
                    uuid_val = str(payload["uuid"])
            if not uuid_val:
                await self._upsert_alias_contents(
                    client,
                    spec.asns_alias,
                    "asn",
                    desired,
                    f"{spec.display_name} destination ASNs managed by Gateway Controller",
                )
                updated = True
            else:
                _u, _alias_dict, existing = await self._get_alias_uuid_and_item(
                    client, spec.asns_alias
                )
                existing_norm = [
                    x.strip().upper().lstrip("AS") for x in existing if x.strip()
                ]
                merged = list(dict.fromkeys([*existing_norm, *desired]))
                if set(merged) != set(existing_norm):
                    await self._upsert_alias_contents(
                        client,
                        spec.asns_alias,
                        "asn",
                        merged,
                        f"{spec.display_name} destination ASNs managed by Gateway Controller",
                    )
                    updated = True
                    desired = merged
            if updated:
                reconf_resp = await client.post(
                    "/api/firewall/alias/reconfigure", json={}
                )
                self._raise_for_status(reconf_resp, "alias/reconfigure")
        return {
            "app_key": spec.app_key,
            "asns_alias": spec.asns_alias,
            "asns": desired,
            "updated": updated,
        }

    async def list_app_blocked_ips(self, spec: ControllableAppSpec) -> list[str]:
        """List IPv4 addresses currently in `spec.devices_alias`."""
        try:
            return await self.list_blocked_alias_ips(spec.devices_alias)
        except OPNsenseClientError as exc:
            if exc.status_code in (400, 404):
                return []
            raise

    async def add_ip_to_app_block_alias(
        self, spec: ControllableAppSpec, ip: str
    ) -> list[str]:
        """Add an IPv4 address to `spec.devices_alias` and sever active states."""
        valid_ip = validate_ipv4_address(ip)
        try:
            ips = await self.add_ip_to_block_alias(
                valid_ip, alias_name=spec.devices_alias
            )
        except OPNsenseClientError as exc:
            if exc.status_code in (400, 404):
                await self.ensure_app_block_aliases_exist(spec)
                ips = await self.add_ip_to_block_alias(
                    valid_ip, alias_name=spec.devices_alias
                )
            else:
                raise
        with suppress(Exception):
            await self.kill_states_for_ip(valid_ip)
        return ips

    async def remove_ip_from_app_block_alias(
        self, spec: ControllableAppSpec, ip: str
    ) -> list[str]:
        """Remove an IPv4 address from `spec.devices_alias`."""
        valid_ip = validate_ipv4_address(ip)
        try:
            return await self.remove_ip_from_block_alias(
                valid_ip, alias_name=spec.devices_alias
            )
        except OPNsenseClientError as exc:
            if exc.status_code in (400, 404):
                return []
            raise

    async def _upsert_alias_contents(
        self,
        client: httpx.AsyncClient,
        alias_name: str,
        alias_type: str,
        items: list[str],
        description: str,
    ) -> list[str]:
        """Create or replace an OPNsense Firewall Alias content list via MVC API (`FB-P18-001`)."""
        clean_items = list(dict.fromkeys(str(i).strip() for i in items if str(i).strip()))
        uuid_resp = await client.get(f"/api/firewall/alias/get_alias_uuid/{alias_name}")
        uuid_val: str | None = None
        if uuid_resp.status_code == 200:
            payload = uuid_resp.json()
            if isinstance(payload, dict) and payload.get("uuid"):
                uuid_val = str(payload["uuid"])

        if not uuid_val:
            add_resp = await client.post(
                "/api/firewall/alias/add_item",
                json={
                    "alias": {
                        "enabled": "1",
                        "name": alias_name,
                        "type": alias_type,
                        "content": "\n".join(clean_items),
                        "description": description,
                    }
                },
            )
            if add_resp.status_code == 400 and alias_type == "asn":
                add_resp = await client.post(
                    "/api/firewall/alias/add_item",
                    json={
                        "alias": {
                            "enabled": "1",
                            "name": alias_name,
                            "type": "network",
                            "content": "\n".join(clean_items),
                            "description": description,
                        }
                    },
                )
            self._raise_for_status(add_resp, f"alias/add_item/{alias_name}")
            return clean_items

        _u, alias_dict, _existing = await self._get_alias_uuid_and_item(client, alias_name)
        upd_resp = await client.post(
            f"/api/firewall/alias/set_item/{uuid_val}",
            json={
                "alias": {
                    "enabled": str(alias_dict.get("enabled", "1")),
                    "name": str(alias_dict.get("name", alias_name)),
                    "type": _extract_selected_option(
                        alias_dict.get("type"), default=alias_type
                    ),
                    "proto": _extract_selected_option(alias_dict.get("proto"), default=""),
                    "interface": _extract_selected_option(
                        alias_dict.get("interface"), default=""
                    ),
                    "counters": str(alias_dict.get("counters", "1")),
                    "updatefreq": str(alias_dict.get("updatefreq", "")),
                    "content": "\n".join(clean_items),
                    "description": str(alias_dict.get("description", description)),
                }
            },
        )
        self._raise_for_status(upd_resp, f"alias/set_item/{uuid_val}")
        return clean_items

    async def ensure_custom_block_aliases_exist(self) -> dict[str, str]:
        """Ensure OPNsense custom domain/ASN/device block aliases exist (`FB-P18-001`)."""
        async with self._create_http_client() as client:
            for alias_name, alias_type, desc in (
                (
                    self._custom_domains_alias,
                    "host",
                    "Custom blocked destination domains managed by Gateway Controller",
                ),
                (
                    self._custom_asns_alias,
                    "asn",
                    "Custom blocked destination ASNs managed by Gateway Controller",
                ),
                (
                    self._custom_devices_alias,
                    "host",
                    "Devices with custom domain/ASN rules managed by Gateway Controller",
                ),
            ):
                uuid_resp = await client.get(
                    f"/api/firewall/alias/get_alias_uuid/{alias_name}"
                )
                uuid_val: str | None = None
                if uuid_resp.status_code == 200:
                    payload = uuid_resp.json()
                    if isinstance(payload, dict) and payload.get("uuid"):
                        uuid_val = str(payload["uuid"])
                if not uuid_val:
                    await self._upsert_alias_contents(
                        client, alias_name, alias_type, [], desc
                    )
            reconf_resp = await client.post("/api/firewall/alias/reconfigure", json={})
            self._raise_for_status(reconf_resp, "alias/reconfigure")
        return {
            "domains_alias": self._custom_domains_alias,
            "asns_alias": self._custom_asns_alias,
            "devices_alias": self._custom_devices_alias,
        }

    async def sync_custom_block_aliases(
        self,
        *,
        domains: list[str],
        asns: list[str],
        device_ips: list[str],
    ) -> dict[str, Any]:
        """Synchronize enabled custom blocked domains, ASNs, and device IPs to OPNsense."""
        numeric_asns = [
            re_val
            for raw in asns
            if (re_val := str(raw).strip().upper().lstrip("AS")) and re_val.isdigit()
        ]
        valid_ips = [validate_ipv4_address(ip) for ip in device_ips if ip and ip.strip()]
        async with self._create_http_client() as client:
            synced_domains = await self._upsert_alias_contents(
                client,
                self._custom_domains_alias,
                "host",
                domains,
                "Custom blocked destination domains managed by Gateway Controller",
            )
            synced_asns = await self._upsert_alias_contents(
                client,
                self._custom_asns_alias,
                "asn",
                numeric_asns,
                "Custom blocked destination ASNs managed by Gateway Controller",
            )
            synced_ips = await self._upsert_alias_contents(
                client,
                self._custom_devices_alias,
                "host",
                valid_ips,
                "Devices with custom domain/ASN rules managed by Gateway Controller",
            )
            reconf_resp = await client.post("/api/firewall/alias/reconfigure", json={})
            self._raise_for_status(reconf_resp, "alias/reconfigure")
        return {
            "domains_alias": self._custom_domains_alias,
            "asns_alias": self._custom_asns_alias,
            "devices_alias": self._custom_devices_alias,
            "domains": synced_domains,
            "asns": synced_asns,
            "device_ips": synced_ips,
        }

    async def ensure_wan_block_alias_exists(self) -> str:
        """Ensure the external WAN IP blocklist alias (`gateway_wan_blocked_ips`) exists."""
        async with self._create_http_client() as client:
            uuid_resp = await client.get(
                f"/api/firewall/alias/get_alias_uuid/{self._wan_block_alias}"
            )
            uuid_val: str | None = None
            if uuid_resp.status_code == 200:
                payload = uuid_resp.json()
                if isinstance(payload, dict) and payload.get("uuid"):
                    uuid_val = str(payload["uuid"])
            if not uuid_val:
                add_resp = await client.post(
                    "/api/firewall/alias/add_item",
                    json={
                        "alias": {
                            "enabled": "1",
                            "name": self._wan_block_alias,
                            "type": "host",
                            "content": "",
                            "description": (
                                "External WAN IP blocklist managed by Gateway Controller"
                            ),
                        }
                    },
                )
                self._raise_for_status(
                    add_resp, f"alias/add_item/{self._wan_block_alias}"
                )
                add_payload = add_resp.json()
                if isinstance(add_payload, dict) and add_payload.get("result") not in (
                    None,
                    "saved",
                    "ok",
                ):
                    raise OPNsenseClientError(
                        f"OPNsense alias add_item rejected creation of "
                        f"'{self._wan_block_alias}': {add_payload}",
                        status_code=400,
                    )
                reconf_resp = await client.post(
                    "/api/firewall/alias/reconfigure", json={}
                )
                self._raise_for_status(reconf_resp, "alias/reconfigure")
        return self._wan_block_alias

    async def list_wan_blocked_ips(self) -> list[str]:
        """List external WAN IPs currently persisted in `gateway_wan_blocked_ips`."""
        try:
            await self.ensure_wan_block_alias_exists()
            async with self._create_http_client() as client:
                return await self._list_alias_ips_via_config_api(
                    client, self._wan_block_alias
                )
        except OPNsenseClientError as exc:
            if exc.status_code in (400, 403, 404):
                try:
                    return await self.list_blocked_alias_ips(self._wan_block_alias)
                except OPNsenseClientError as inner_exc:
                    if inner_exc.status_code in (400, 404):
                        return []
                    raise
            raise

    async def add_ip_to_wan_block_alias(self, ip: str) -> list[str]:
        """Add an external IPv4 to persistent `gateway_wan_blocked_ips` and reconfigure."""
        valid_ip = validate_ipv4_address(ip)
        await self.ensure_wan_block_alias_exists()
        try:
            async with self._create_http_client() as client:
                ips = await self._mutate_alias_ips_via_config_api(
                    client, self._wan_block_alias, add_ip=valid_ip
                )
        except OPNsenseClientError as exc:
            if exc.status_code in (400, 403, 404):
                ips = await self.add_ip_to_block_alias(
                    valid_ip, alias_name=self._wan_block_alias
                )
            else:
                raise
        try:
            async with self._create_http_client() as client:
                await client.post(
                    f"/api/firewall/alias_util/add/{self._wan_block_alias}",
                    json={"address": valid_ip},
                )
        except httpx.HTTPError:
            pass
        try:
            await self.kill_states_for_ip(valid_ip)
        except (OPNsenseClientError, httpx.HTTPError):
            pass
        return ips

    async def remove_ip_from_wan_block_alias(self, ip: str) -> list[str]:
        """Remove an external IPv4 from persistent `gateway_wan_blocked_ips` and reconfigure."""
        valid_ip = validate_ipv4_address(ip)
        try:
            async with self._create_http_client() as client:
                ips = await self._mutate_alias_ips_via_config_api(
                    client, self._wan_block_alias, remove_ip=valid_ip
                )
        except OPNsenseClientError as exc:
            if exc.status_code == 404:
                return []
            if exc.status_code in (400, 403):
                try:
                    return await self.remove_ip_from_block_alias(
                        valid_ip, alias_name=self._wan_block_alias
                    )
                except OPNsenseClientError as inner_exc:
                    if inner_exc.status_code in (400, 404):
                        return []
                    raise
            raise
        try:
            async with self._create_http_client() as client:
                await client.post(
                    f"/api/firewall/alias_util/delete/{self._wan_block_alias}",
                    json={"address": valid_ip},
                )
        except httpx.HTTPError:
            pass
        return ips

    async def _detect_opnsense_version(self) -> str:
        """Probe OPNsense firmware running version when permitted; fall back safely."""
        if getattr(self._settings, "app_env", "") == "testing":
            return DEFAULT_OPNSENSE_VERSION_FALLBACK
        try:
            async with self._create_http_client() as client:
                for endpoint in (
                    "/api/core/firmware/running",
                    "/api/core/firmware/info",
                    "/api/core/firmware/status",
                ):
                    resp = await client.get(endpoint)
                    if resp.status_code == 200:
                        detected = extract_opnsense_version(resp.json())
                        if detected:
                            return detected
        except Exception:  # noqa: S110
            pass
        return DEFAULT_OPNSENSE_VERSION_FALLBACK

    @staticmethod
    def _raise_for_status(resp: httpx.Response, endpoint_label: str) -> None:
        if resp.status_code in (401, 403):
            raise OPNsenseClientError(
                f"OPNsense authentication/privilege rejected "
                f"({resp.status_code}) on {endpoint_label}",
                status_code=resp.status_code,
            )
        if resp.status_code == 404:
            raise OPNsenseClientError(
                f"OPNsense endpoint or resource not found (404) on {endpoint_label}",
                status_code=404,
            )
        if resp.status_code >= 400:
            raise OPNsenseClientError(
                f"OPNsense HTTP {resp.status_code} error on {endpoint_label}",
                status_code=resp.status_code,
            )

    async def check_health(self) -> ServiceHealthStatus:
        """Probe OPNsense ARP, Dnsmasq leases, and block alias readiness."""
        start = time.perf_counter()
        try:
            arp_entries = await self.get_arp_table()
            lease_entries = await self.get_dnsmasq_leases()
        except OPNsenseClientError as exc:
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            return ServiceHealthStatus(
                service="opnsense",
                status="unhealthy",
                latency_ms=elapsed,
                message=str(exc),
                details={"base_url": self._base_url, "status_code": exc.status_code},
            )
        except httpx.HTTPError as exc:
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            return ServiceHealthStatus(
                service="opnsense",
                status="unhealthy",
                latency_ms=elapsed,
                message=f"OPNsense connection failed: {exc.__class__.__name__}: {exc}",
                details={"base_url": self._base_url},
            )

        # Check whether the configured block alias exists and is queryable
        try:
            blocked_ips = await self.list_blocked_alias_ips()
            opnsense_version = await self._detect_opnsense_version()
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            return ServiceHealthStatus(
                service="opnsense",
                status="healthy",
                latency_ms=elapsed,
                message="OPNsense API connected (ARP, Dnsmasq leases, and block alias verified).",
                details={
                    "base_url": self._base_url,
                    "version": opnsense_version,
                    "arp_count": len(arp_entries),
                    "dnsmasq_lease_count": len(lease_entries),
                    "block_alias": self._alias_name,
                    "blocked_ip_count": len(blocked_ips),
                },
            )
        except (OPNsenseClientError, httpx.HTTPError) as exc:
            opnsense_version = await self._detect_opnsense_version()
            elapsed = round((time.perf_counter() - start) * 1000, 2)
            return ServiceHealthStatus(
                service="opnsense",
                status="degraded",
                latency_ms=elapsed,
                message=(
                    f"OPNsense connected, but block alias '{self._alias_name}' "
                    f"could not be listed: {exc}"
                ),
                details={
                    "base_url": self._base_url,
                    "version": opnsense_version,
                    "arp_count": len(arp_entries),
                    "dnsmasq_lease_count": len(lease_entries),
                    "block_alias": self._alias_name,
                },
            )

    async def get_destination_nat_details(
        self,
    ) -> tuple[dict[tuple[str, int, str], int], dict[tuple[str, int, str], str]]:
        """Discover external WAN port mappings and rule descriptions from OPNsense D-NAT."""
        mappings: dict[tuple[str, int, str], int] = {}
        descriptions: dict[tuple[str, int, str], str] = {}
        try:
            async with self._create_http_client() as client:
                # 1. Try MVC Destination NAT rules if privilege is assigned
                try:
                    dnat_resp = await client.post(
                        "/api/firewall/d_nat/searchRule", json={}
                    )
                    if dnat_resp.status_code == 200:
                        rows = (dnat_resp.json() or {}).get("rows") or []
                        for row in rows:
                            if str(row.get("disabled", "0")) == "1":
                                continue
                            target_ip = str(
                                row.get("target") or row.get("dst_addr") or ""
                            ).strip()
                            local_p = str(
                                row.get("local-port")
                                or row.get("local_port")
                                or row.get("dst_port")
                                or ""
                            ).strip()
                            ext_p = str(
                                row.get("destination_port")
                                or row.get("dst_port")
                                or local_p
                            ).strip()
                            proto = (
                                str(row.get("protocol") or row.get("proto") or "tcp")
                                .strip()
                                .lower()
                            )
                            descr = str(
                                row.get("descr") or row.get("description") or ""
                            ).strip()
                            if (
                                target_ip
                                and local_p.isdigit()
                                and ext_p.isdigit()
                            ):
                                key = (target_ip, int(local_p), proto)
                                mappings[key] = int(ext_p)
                                if descr:
                                    descriptions[key] = descr
                except httpx.HTTPError:
                    pass

                # 2. Inspect active PF states for inbound NAT port translations
                try:
                    states_resp = await client.post(
                        "/api/diagnostics/firewall/query_states",
                        json={"rowCount": 1500},
                    )
                    if states_resp.status_code == 200:
                        for row in (states_resp.json() or {}).get("rows") or []:
                            if str(row.get("direction") or "").lower() != "in":
                                continue
                            nat_addr = str(row.get("nat_addr") or "").strip()
                            nat_port = str(row.get("nat_port") or "").strip()
                            dst_addr = str(row.get("dst_addr") or "").strip()
                            dst_port = str(row.get("dst_port") or "").strip()
                            proto = (
                                str(row.get("proto") or "tcp").strip().lower()
                            )
                            if (
                                not nat_addr
                                or nat_addr.startswith("192.168.")
                                or nat_addr.startswith("10.")
                                or nat_addr.startswith("127.")
                            ):
                                continue
                            if (
                                dst_addr
                                and nat_port.isdigit()
                                and dst_port.isdigit()
                            ):
                                mappings[(dst_addr, int(dst_port), proto)] = int(
                                    nat_port
                                )
                except httpx.HTTPError:
                    pass
        except Exception:  # noqa: S110
            pass
        return mappings, descriptions

    async def get_destination_nat_mappings(
        self,
    ) -> dict[tuple[str, int, str], int]:
        """Discover external WAN port -> internal `(lan_ip, lan_port, proto)` mappings."""
        mappings, _ = await self.get_destination_nat_details()
        return mappings
