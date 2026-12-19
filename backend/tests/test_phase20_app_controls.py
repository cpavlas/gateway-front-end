"""Phase 20 (`v1.3.3`) tests for extensible group app controls & Roblox tracker (`FB-P20-001`)."""

from __future__ import annotations

import json
import socket as socket_mod
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
from httpx import AsyncClient
from sqlalchemy import select

from app.clients.elasticsearch import (
    _build_app_usage_agg,
    _extract_app_usage,
    build_observed_app_domains_query,
    extract_observed_app_domains,
)
from app.clients.opnsense import OPNsenseClient
from app.config import ALL_TELEMETRY_APP_KEYS, Settings
from app.core.app_registry import (
    ROBLOX_APP_SPEC,
    YOUTUBE_APP_SPEC,
    get_controllable_app,
    is_controllable_app_key,
    list_controllable_apps,
    list_non_global_controllable_apps,
    normalize_app_alias_domains,
    plan_app_domains_alias_sync,
    validate_app_alias_domain,
)
from app.db import get_session_factory
from app.models import (
    Device,
    DeviceAppState,
    DeviceGroup,
    DeviceGroupMembership,
    GroupAppPolicy,
    RecurringSchedule,
    infer_audit_label,
    resolve_local_date_iso,
    utc_now,
    validate_daily_app_limit_minutes,
)
from app.services.audit_and_backup_service import (
    export_configuration_backup,
    restore_configuration_backup,
)
from app.services.group_service import (
    GroupAppPolicyInput,
    GroupCreateRequest,
    GroupUpdateRequest,
    block_group_app,
    build_group_app_policy_views,
    create_group,
    get_group_by_id,
    resolve_group_today_app_minutes,
    unblock_group_app,
    update_group,
)
from app.services.schedule_service import (
    collect_group_app_policy_targets,
    normalize_schedule_block_mode,
    plan_app_policy_actions,
    reconcile_schedules_and_policies,
)
from app.services.timer_service import (
    ActiveOverrideInfo,
    TimerStartRequest,
    cancel_override,
    start_group_override,
)


def test_app_registry_and_model_validators() -> None:
    """Verify declarative registry lookups, suffix checks, and audit/quota validators."""
    assert is_controllable_app_key("youtube")
    assert is_controllable_app_key("ROBLOX")
    assert not is_controllable_app_key("unknown_app")
    assert not is_controllable_app_key(None)

    all_apps = list_controllable_apps()
    assert [a.app_key for a in all_apps] == ["youtube", "roblox"]
    assert [a.app_key for a in list_non_global_controllable_apps()] == ["roblox"]
    assert get_controllable_app("youtube") == YOUTUBE_APP_SPEC
    assert get_controllable_app("roblox") == ROBLOX_APP_SPEC
    with pytest.raises(ValueError, match="Unsupported controllable app"):
        get_controllable_app("bogus")

    assert validate_app_alias_domain(ROBLOX_APP_SPEC, " GameJoin.Roblox.COM. ") == (
        "gamejoin.roblox.com"
    )
    assert validate_app_alias_domain(ROBLOX_APP_SPEC, "evil.example.com") is None
    assert validate_app_alias_domain(ROBLOX_APP_SPEC, "0.0.0.0") is None
    assert validate_app_alias_domain(ROBLOX_APP_SPEC, "bad host.roblox.com") is None

    normalized = normalize_app_alias_domains(
        ROBLOX_APP_SPEC,
        ["c0.rbxcdn.com", "evil.example.com", "0.0.0.0"],
    )
    assert "c0.rbxcdn.com" in normalized
    assert "roblox.com" in normalized
    assert "evil.example.com" not in normalized

    merged, missing, removed = plan_app_domains_alias_sync(
        ROBLOX_APP_SPEC,
        ["roblox.com", "0.0.0.0", "198.51.100.5"],
        ["roblox.com", "c0.rbxcdn.com"],
    )
    assert merged == ["roblox.com", "c0.rbxcdn.com"]
    assert missing == ["c0.rbxcdn.com"]
    assert removed == ["0.0.0.0", "198.51.100.5"]

    assert validate_daily_app_limit_minutes(None) is None
    assert validate_daily_app_limit_minutes(60) == 60
    with pytest.raises(ValueError):
        validate_daily_app_limit_minutes(0)
    with pytest.raises(ValueError):
        validate_daily_app_limit_minutes(1441)
    with pytest.raises(ValueError):
        validate_daily_app_limit_minutes(True)  # type: ignore[arg-type]

    assert infer_audit_label("group.youtube_block") == "YOUTUBE_CONTROL"
    assert infer_audit_label("group.app_block.roblox") == "APP_CONTROL"
    assert infer_audit_label("policy_enforce_app_roblox") == "APP_CONTROL"
    assert normalize_schedule_block_mode("roblox") == "roblox"
    assert normalize_schedule_block_mode("youtube") == "youtube"
    assert normalize_schedule_block_mode("invalid") == "internet"
    assert normalize_schedule_block_mode(None) == "internet"
    assert "roblox" in ALL_TELEMETRY_APP_KEYS


def test_roblox_calibrated_es_telemetry_and_observed_domains() -> None:
    """Verify Roblox ES aggregation excludes idle noise and includes AS22697 + active domains."""
    agg_def = _build_app_usage_agg("UTC", enabled_apps=["roblox"])
    roblox_filter = agg_def["filters"]["filters"]["roblox"]
    must_not = roblox_filter["bool"]["must_not"]
    excluded_terms: list[str] = []
    for clause in must_not:
        if "terms" in clause and "dns.question.name" in clause["terms"]:
            excluded_terms.extend(clause["terms"]["dns.question.name"])
    assert "clientsettingscdn.roblox.com" in excluded_terms
    assert "ecsv2.roblox.com" in excluded_terms
    assert "apis.roblox.com" in excluded_terms

    should_clauses = roblox_filter["bool"]["should"]
    assert {"term": {"destination.as.number": 22697}} in should_clauses
    assert any(
        "gamejoin.roblox.com" in (c.get("terms") or {}).get("dns.question.name", [])
        for c in should_clauses
    )

    # Verify min_slot_docs == 5 for roblox
    raw_aggs = {
        "app_usage": {
            "buckets": {
                "roblox": {
                    "doc_count": 25,
                    "bytes": {"value": 102400},
                    "dns_queries": {"doc_count": 5},
                    "last_active": {"value_as_string": "2026-12-19T12:00:00Z"},
                    "by_device": {
                        "devices": {
                            "buckets": [
                                {
                                    "key": "192.168.1.50",
                                    "doc_count": 25,
                                    "bytes": {"value": 102400},
                                    "dns_queries": {"doc_count": 5},
                                    "active_slots": {
                                        "buckets": [
                                            {"key_as_string": "t1", "doc_count": 3},
                                            {"key_as_string": "t2", "doc_count": 12},
                                            {"key_as_string": "t3", "doc_count": 8},
                                        ]
                                    },
                                }
                            ]
                        }
                    },
                }
            }
        }
    }
    extracted = _extract_app_usage(raw_aggs, window="24h")
    roblox_item = next(item for item in extracted if item["app_key"] == "roblox")
    assert roblox_item["display_name"] == "Roblox"
    # Only t2 & t3 meet min_slot_docs >= 5 (2 * 5m = 10m)
    assert roblox_item["active_minutes"] == 10

    obs_q = build_observed_app_domains_query("roblox", window="30d")
    assert obs_q["aggs"]["observed_domains"]["terms"]["size"] == 1000
    yt_obs_q = build_observed_app_domains_query("youtube", window="30d")
    assert yt_obs_q["aggs"]["observed_domains"]["terms"]["size"] == 1000

    parsed = extract_observed_app_domains(
        "roblox",
        {
            "aggregations": {
                "observed_domains": {
                    "buckets": [
                        {"key": "c0.rbxcdn.com", "doc_count": 15},
                        {"key": "gamejoin.roblox.com", "doc_count": 12},
                        {"key": "evil.example.com", "doc_count": 99},
                    ]
                }
            }
        },
    )
    assert parsed == ["c0.rbxcdn.com", "gamejoin.roblox.com"]


@pytest.mark.asyncio
@respx.mock
async def test_opnsense_generic_app_alias_lifecycle_and_kill_states(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify OPNsense per-app alias creation, domain scrubbing, ASN sync & kill_states."""
    opn_base = test_settings.opnsense_base_url
    alias_uuids: dict[str, str] = {}
    alias_store: dict[str, list[str]] = {}
    alias_types: dict[str, str] = {}
    killed_ips: list[str] = []
    runtime_domain_ips: list[str] = []

    def _alias_uuid(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        if name in alias_uuids:
            return httpx.Response(200, json={"uuid": alias_uuids[name]})
        return httpx.Response(200, json=[])

    def _add_item(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        alias = body["alias"]
        name = alias["name"]
        uid = f"uuid-{name}"
        alias_uuids[name] = uid
        alias_types[name] = alias["type"]
        alias_store[name] = [
            line.strip() for line in alias.get("content", "").splitlines() if line.strip()
        ]
        return httpx.Response(200, json={"result": "saved", "uuid": uid})

    def _get_item(request: httpx.Request) -> httpx.Response:
        uid = request.url.path.rsplit("/", 1)[-1]
        name = next(k for k, v in alias_uuids.items() if v == uid)
        return httpx.Response(
            200,
            json={
                "alias": {
                    "enabled": "1",
                    "name": name,
                    "type": {alias_types[name]: {"selected": 1}},
                    "content": {
                        entry: {"selected": 1} for entry in alias_store.get(name, [])
                    },
                }
            },
        )

    def _set_item(request: httpx.Request) -> httpx.Response:
        uid = request.url.path.rsplit("/", 1)[-1]
        name = next(k for k, v in alias_uuids.items() if v == uid)
        body = json.loads(request.content.decode())
        alias_store[name] = [
            line.strip()
            for line in body["alias"].get("content", "").splitlines()
            if line.strip()
        ]
        return httpx.Response(200, json={"result": "saved"})

    def _util_list(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(
            200, json={"rows": [{"ip": ip} for ip in alias_store.get(name, [])]}
        )

    def _util_add(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        addr = json.loads(request.content.decode())["address"]
        if name == ROBLOX_APP_SPEC.domains_alias:
            runtime_domain_ips.append(addr)
        else:
            alias_store.setdefault(name, [])
            if addr not in alias_store[name]:
                alias_store[name].append(addr)
        return httpx.Response(200, json={"status": "done"})

    def _util_delete(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        addr = json.loads(request.content.decode())["address"]
        if addr in alias_store.get(name, []):
            alias_store[name].remove(addr)
        return httpx.Response(200, json={"status": "done"})

    def _kill_states(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        killed_ips.append(body.get("filter", ""))
        return httpx.Response(200, json={"dropped_states": 3})

    respx.get(url__regex=rf"{opn_base}/api/firewall/alias/get_alias_uuid/.*").mock(
        side_effect=_alias_uuid
    )
    respx.post(f"{opn_base}/api/firewall/alias/add_item").mock(side_effect=_add_item)
    respx.get(url__regex=rf"{opn_base}/api/firewall/alias/get_item/.*").mock(
        side_effect=_get_item
    )
    respx.post(url__regex=rf"{opn_base}/api/firewall/alias/set_item/.*").mock(
        side_effect=_set_item
    )
    respx.post(f"{opn_base}/api/firewall/alias/reconfigure").mock(
        return_value=httpx.Response(200, json={"status": "ok"})
    )
    respx.get(url__regex=rf"{opn_base}/api/firewall/alias_util/list/.*").mock(
        side_effect=_util_list
    )
    respx.post(url__regex=rf"{opn_base}/api/firewall/alias_util/add/.*").mock(
        side_effect=_util_add
    )
    respx.post(url__regex=rf"{opn_base}/api/firewall/alias_util/delete/.*").mock(
        side_effect=_util_delete
    )
    respx.post(f"{opn_base}/api/diagnostics/firewall/kill_states").mock(
        side_effect=_kill_states
    )

    monkeypatch.setattr(
        socket_mod,
        "getaddrinfo",
        lambda host, port, *_args, **_kwargs: [
            (socket_mod.AF_INET, socket_mod.SOCK_STREAM, 6, "", ("0.0.0.0", 443)),
            (socket_mod.AF_INET, socket_mod.SOCK_STREAM, 6, "", ("128.116.1.3", 443)),
        ]
        if "rbxcdn.com" in str(host)
        else [],
    )

    prod_like = test_settings.model_copy(update={"app_env": "production"})
    opn = OPNsenseClient(prod_like)

    ensured = await opn.ensure_app_block_aliases_exist(ROBLOX_APP_SPEC)
    assert set(ensured["created_aliases"]) == {
        "gateway_roblox_blocked_devices",
        "gateway_roblox_domains",
        "gateway_roblox_asns",
    }
    assert alias_types["gateway_roblox_asns"] == "asn"
    assert alias_store["gateway_roblox_asns"] == ["22697"]

    # Inject sinkhole entry and verify scrubbing + public-only IP resolution
    alias_store["gateway_roblox_domains"].append("0.0.0.0")
    sync_res = await opn.sync_app_domains_alias(
        ROBLOX_APP_SPEC, ["c0.rbxcdn.com"], resolve_runtime_ips=True
    )
    assert "c0.rbxcdn.com" in sync_res["added_domains"]
    assert "0.0.0.0" in sync_res["removed_entries"]
    assert "0.0.0.0" not in alias_store["gateway_roblox_domains"]
    assert "0.0.0.0" not in runtime_domain_ips
    assert "128.116.1.3" in runtime_domain_ips

    asn_sync = await opn.sync_app_asns_alias(ROBLOX_APP_SPEC)
    assert asn_sync["asns"] == ["22697"]
    assert asn_sync["updated"] is False

    await opn.add_ip_to_app_block_alias(ROBLOX_APP_SPEC, "192.168.1.50")
    assert "192.168.1.50" in await opn.list_app_blocked_ips(ROBLOX_APP_SPEC)
    assert "192.168.1.50" in killed_ips

    await opn.remove_ip_from_app_block_alias(ROBLOX_APP_SPEC, "192.168.1.50")
    assert "192.168.1.50" not in await opn.list_app_blocked_ips(ROBLOX_APP_SPEC)


@pytest.mark.asyncio
async def test_group_app_policies_schedule_bonus_timer_and_backup_roundtrip(
    initialized_db: Settings,
    async_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify full Group Roblox policy lifecycle, schedules, Bonus Timer & backup/restore."""
    login_resp = await async_client.post(
        "/api/v1/auth/login",
        json={
            "username": initialized_db.admin_username,
            "password": initialized_db.admin_password.get_secret_value(),
        },
    )
    assert login_resp.status_code == 200

    # 1. System controllable apps endpoint
    apps_resp = await async_client.get("/api/v1/system/controllable-apps")
    assert apps_resp.status_code == 200
    apps_list = apps_resp.json()["apps"]
    assert any(a["app_key"] == "youtube" and a["show_global_quick_toggle"] for a in apps_list)
    assert any(
        a["app_key"] == "roblox"
        and not a["show_global_quick_toggle"]
        and a["asns_alias"] == "gateway_roblox_asns"
        for a in apps_list
    )

    session_factory = get_session_factory(initialized_db)
    app_alias_ips: set[str] = set()
    killed_ips: list[str] = []

    class FakeOPNsense:
        def __init__(self) -> None:
            self.yt_ips: set[str] = set()
            self.wan_ips: set[str] = set()

        async def list_blocked_alias_ips(self) -> list[str]:
            return sorted(self.wan_ips)

        async def add_ip_to_block_alias(self, ip: str) -> list[str]:
            self.wan_ips.add(ip)
            return sorted(self.wan_ips)

        async def remove_ip_from_block_alias(self, ip: str) -> list[str]:
            self.wan_ips.discard(ip)
            return sorted(self.wan_ips)

        async def kill_states_for_ip(self, ip: str) -> int:
            killed_ips.append(ip)
            return 1

        async def ensure_app_block_aliases_exist(self, spec: Any) -> dict[str, Any]:
            return {"app_key": spec.app_key, "created_aliases": []}

        async def sync_app_domains_alias(
            self, spec: Any, extra_domains: list[str] | None = None
        ) -> dict[str, Any]:
            return {"added_domains": [], "added_ips": []}

        async def sync_app_asns_alias(self, spec: Any) -> dict[str, Any]:
            return {"updated": False}

        async def list_app_blocked_ips(self, spec: Any) -> list[str]:
            return sorted(app_alias_ips)

        async def add_ip_to_app_block_alias(self, spec: Any, ip: str) -> list[str]:
            app_alias_ips.add(ip)
            killed_ips.append(ip)
            return sorted(app_alias_ips)

        async def remove_ip_from_app_block_alias(self, spec: Any, ip: str) -> list[str]:
            app_alias_ips.discard(ip)
            return sorted(app_alias_ips)

        async def remove_ip_from_youtube_block_alias(self, ip: str) -> list[str]:
            self.yt_ips.discard(ip)
            return sorted(self.yt_ips)

    fake_opn = FakeOPNsense()

    class FakeES:
        async def fetch_group_analytics(
            self, **_kwargs: Any
        ) -> dict[str, Any]:
            return {
                "application_usage": [
                    {"app_key": "roblox", "active_minutes": 45},
                    {"app_key": "youtube", "active_minutes": 10},
                ]
            }

        async def fetch_observed_app_domains(
            self, app_key: str, *, window: str = "30d", size: int = 1000
        ) -> list[str]:
            return ["c0.rbxcdn.com"]

    fake_es = FakeES()

    async with session_factory() as db:
        dev = Device(
            mac_address="aa:bb:cc:dd:ee:01",
            ipv4_address="192.168.1.50",
            hostname="kids-tablet",
            is_online=True,
            first_seen_at=utc_now(),
            last_seen_at=utc_now(),
        )
        db.add(dev)
        await db.commit()
        await db.refresh(dev)

        # Create group with Roblox daily limit 30m (usage is 45m -> quota reached)
        grp = await create_group(
            db,
            initialized_db,
            GroupCreateRequest(
                name="Kids Profiles",
                device_ids=[dev.id],
                app_policies=[
                    GroupAppPolicyInput(
                        app_key="roblox",
                        is_enabled=True,
                        daily_limit_minutes=30,
                        is_manually_blocked=False,
                    )
                ],
            ),
            actor="admin",
        )
        assert len(grp.app_policies) == 1
        assert grp.app_policies[0].app_key == "roblox"
        assert grp.app_policies[0].daily_limit_minutes == 30

        # Resolve today minutes explicitly using fake ES
        grp_row = (
            await db.execute(select(DeviceGroup).where(DeviceGroup.id == grp.id))
        ).scalar_one()
        pol_rows = list((await db.execute(select(GroupAppPolicy))).scalars().all())
        mem_rows = list((await db.execute(select(DeviceGroupMembership))).scalars().all())
        mins_map = await resolve_group_today_app_minutes(
            initialized_db, [grp_row], pol_rows, mem_rows, [dev], es_client=fake_es  # type: ignore[arg-type]
        )
        assert mins_map[(grp.id, "roblox")] == 45

        # Reconcile -> should block Roblox due to quota (45m >= 30m)
        await reconcile_schedules_and_policies(
            db,
            fake_opn,  # type: ignore[arg-type]
            initialized_db,
            es_client=fake_es,  # type: ignore[arg-type]
            group_today_app_minutes={(grp.id, "roblox"): 45},
        )
        assert "192.168.1.50" in app_alias_ips
        st = (
            await db.execute(
                select(DeviceAppState).where(
                    DeviceAppState.device_id == dev.id,
                    DeviceAppState.app_key == "roblox",
                )
            )
        ).scalar_one()
        assert st.is_blocked is True
        assert st.block_reason == "quota"

        # Bonus Timer (Option 4a) lifts Roblox block immediately
        await start_group_override(
            db,
            fake_opn,  # type: ignore[arg-type]
            initialized_db,
            grp.id,
            TimerStartRequest(mode="bonus", duration_minutes=20),
            actor="admin",
        )
        assert "192.168.1.50" not in app_alias_ips

        # While Bonus Timer is active, reconciler keeps Roblox unblocked
        await reconcile_schedules_and_policies(
            db,
            fake_opn,  # type: ignore[arg-type]
            initialized_db,
            es_client=fake_es,  # type: ignore[arg-type]
            group_today_app_minutes={(grp.id, "roblox"): 45},
        )
        assert "192.168.1.50" not in app_alias_ips

        # Manual inline block / unblock
        blocked_res = await block_group_app(
            db, fake_opn, initialized_db, grp.id, "roblox", actor="admin"  # type: ignore[arg-type]
        )
        assert blocked_res.action == "app_block"
        assert "192.168.1.50" in app_alias_ips
        assert any(p.is_manually_blocked for p in blocked_res.group.app_policies)

        unblocked_res = await unblock_group_app(
            db, fake_opn, initialized_db, grp.id, "roblox", actor="admin"  # type: ignore[arg-type]
        )
        assert unblocked_res.action == "app_unblock"
        assert "192.168.1.50" not in app_alias_ips

        # Raising quota above today's minutes via update_group clears state cleanly
        updated = await update_group(
            db,
            initialized_db,
            grp.id,
            GroupUpdateRequest(
                app_policies=[
                    GroupAppPolicyInput(
                        app_key="roblox",
                        is_enabled=True,
                        daily_limit_minutes=90,
                        is_manually_blocked=False,
                    )
                ]
            ),
            actor="admin",
            opnsense=fake_opn,  # type: ignore[arg-type]
            es_client=fake_es,  # type: ignore[arg-type]
        )
        assert updated.app_policies[0].daily_limit_minutes == 90

        # Add recurring Roblox-only schedule active right now & verify backup/restore
        sched = RecurringSchedule(
            name="Roblox Bedtime",
            target_type="group",
            group_id=grp.id,
            block_mode="roblox",
            days_of_week="0,1,2,3,4,5,6",
            start_time="00:00",
            end_time="23:59",
            timezone="UTC",
            is_enabled=True,
        )
        db.add(sched)
        await db.commit()

        backup = await export_configuration_backup(db)
        exported_grp = next(g for g in backup.groups if g.name == "Kids Profiles")
        assert len(exported_grp.app_policies) == 1
        assert exported_grp.app_policies[0].app_key == "roblox"
        assert exported_grp.app_policies[0].daily_limit_minutes == 90
        exported_sched = next(s for s in backup.schedules if s.name == "Roblox Bedtime")
        assert exported_sched.block_mode == "roblox"

        # Restore round-trip
        restore_sum = await restore_configuration_backup(db, backup, actor="admin")
        assert restore_sum.groups_upserted >= 1
        assert restore_sum.schedules_upserted >= 1

        # Pure sync helper assertions for sysmon coverage
        pol_map, managed = collect_group_app_policy_targets(
            "roblox",
            [grp_row],
            [
                GroupAppPolicy(
                    id=1,
                    group_id=grp.id,
                    app_key="roblox",
                    is_enabled=True,
                    daily_limit_minutes=30,
                    is_manually_blocked=False,
                )
            ],
            {grp.id: [dev.id]},
            {(grp.id, "roblox"): 40},
        )
        assert dev.id in managed
        assert pol_map[dev.id][1] == "quota"

        to_blk, to_unblk = plan_app_policy_actions(
            "roblox",
            [dev],
            [sched],
            {},
            pol_map,
            {
                dev.id: ActiveOverrideInfo(
                    id=1,
                    target_type="group",
                    target_id=grp.id,
                    target_name="Kids Profiles",
                    mode="bonus",
                    duration_minutes=20,
                    remaining_seconds=600,
                    expires_at=(datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
                    created_at=datetime.now(UTC).isoformat(),
                    created_by="admin",
                    is_active=True,
                )
            },
            {grp.id: [dev.id]},
            {"192.168.1.50"},
            {dev.id},
            frozenset(),
            managed_device_ids=managed,
        )
        assert to_blk == []
        assert [d.id for d in to_unblk] == [dev.id]

        # Test build_group_app_policy_views 6-state matrix (`BUG-P20-002`)
        loaded_grp = await get_group_by_id(db, initialized_db, grp.id)
        today_iso = resolve_local_date_iso(initialized_db.tz)
        tomorrow_utc = datetime.now(UTC) + timedelta(days=1)
        bonus_ov = ActiveOverrideInfo(
            id=1,
            target_type="group",
            target_id=grp.id,
            target_name="Kids Profiles",
            mode="bonus",
            duration_minutes=20,
            remaining_seconds=600,
            expires_at=(datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
            created_at=datetime.now(UTC).isoformat(),
            created_by="admin",
            is_active=True,
        )

        # (1) Normal allowed
        v_allowed = build_group_app_policy_views(
            grp_row,
            loaded_grp.members,
            [
                GroupAppPolicy(
                    id=1,
                    group_id=grp.id,
                    app_key="roblox",
                    is_enabled=True,
                    daily_limit_minutes=60,
                    is_manually_blocked=False,
                )
            ],
            {(grp.id, "roblox"): 15},
            app_schedule_group_ids={"roblox": set()},
            tz_name=initialized_db.tz,
        )
        assert v_allowed[0].effective_status == "allowed"
        assert v_allowed[0].block_reason is None

        # (2) Quota reached
        views = build_group_app_policy_views(
            grp_row,
            loaded_grp.members,
            [
                GroupAppPolicy(
                    id=1,
                    group_id=grp.id,
                    app_key="roblox",
                    is_enabled=True,
                    daily_limit_minutes=30,
                    is_manually_blocked=False,
                )
            ],
            {(grp.id, "roblox"): 45},
            app_schedule_group_ids={"roblox": set()},
            tz_name=initialized_db.tz,
        )
        assert views[0].is_quota_reached is True
        assert views[0].effective_status == "blocked"
        assert views[0].block_reason == "quota"

        # (3) Quota bypassed today after clicking Enable
        bypassed_pol = GroupAppPolicy(
            id=1,
            group_id=grp.id,
            app_key="roblox",
            is_enabled=True,
            daily_limit_minutes=30,
            is_manually_blocked=False,
            quota_bypassed_date=today_iso,
        )
        v_bypass = build_group_app_policy_views(
            grp_row,
            loaded_grp.members,
            [bypassed_pol],
            {(grp.id, "roblox"): 45},
            app_schedule_group_ids={"roblox": set()},
            tz_name=initialized_db.tz,
        )
        assert v_bypass[0].is_quota_reached is True
        assert v_bypass[0].is_quota_bypassed is True
        assert v_bypass[0].effective_status == "allowed"
        assert v_bypass[0].block_reason is None
        # Reconciler skips bypassed quota today, enforces again tomorrow
        pm_today, _ = collect_group_app_policy_targets(
            "roblox", [grp_row], [bypassed_pol], {grp.id: [dev.id]}, {(grp.id, "roblox"): 45},
            tz_name=initialized_db.tz, now_utc=datetime.now(UTC),
        )
        assert dev.id not in pm_today
        pm_tomorrow, _ = collect_group_app_policy_targets(
            "roblox", [grp_row], [bypassed_pol], {grp.id: [dev.id]}, {(grp.id, "roblox"): 45},
            tz_name=initialized_db.tz, now_utc=tomorrow_utc,
        )
        assert pm_tomorrow[dev.id][1] == "quota"

        # (4) Bonus active while quota reached -> allowed (is_bonus_active=True)
        v_bonus = build_group_app_policy_views(
            grp_row,
            loaded_grp.members,
            [
                GroupAppPolicy(
                    id=1,
                    group_id=grp.id,
                    app_key="roblox",
                    is_enabled=True,
                    daily_limit_minutes=30,
                    is_manually_blocked=False,
                )
            ],
            {(grp.id, "roblox"): 45},
            active_override=bonus_ov,
            app_schedule_group_ids={"roblox": set()},
            tz_name=initialized_db.tz,
        )
        assert v_bonus[0].is_bonus_active is True
        assert v_bonus[0].effective_status == "allowed"
        assert v_bonus[0].block_reason is None

        # (5) Manual disable DURING Bonus Time stays blocked (selective YT-only bonus)
        manual_pol = GroupAppPolicy(
            id=1,
            group_id=grp.id,
            app_key="roblox",
            is_enabled=True,
            daily_limit_minutes=30,
            is_manually_blocked=True,
        )
        v_manual_bonus = build_group_app_policy_views(
            grp_row,
            loaded_grp.members,
            [manual_pol],
            {(grp.id, "roblox"): 45},
            active_override=bonus_ov,
            app_schedule_group_ids={"roblox": set()},
            tz_name=initialized_db.tz,
        )
        assert v_manual_bonus[0].effective_status == "blocked"
        assert v_manual_bonus[0].block_reason == "manual"
        pm_man, mgd_man = collect_group_app_policy_targets(
            "roblox", [grp_row], [manual_pol], {grp.id: [dev.id]}, {(grp.id, "roblox"): 45},
            tz_name=initialized_db.tz,
        )
        blk_man, unblk_man = plan_app_policy_actions(
            "roblox", [dev], [], {}, pm_man, {dev.id: bonus_ov},
            {grp.id: [dev.id]}, set(), set(), frozenset(), managed_device_ids=mgd_man,
        )
        assert [d.id for d, _, _ in blk_man] == [dev.id]
        assert unblk_man == []

        # (6) Live unblock_group_app (outside Bonus Time & active schedule) sets quota_bypassed_date
        from app.services.timer_service import cancel_active_overrides_for_group

        await cancel_active_overrides_for_group(db, grp.id, utc_now())
        sched.is_enabled = False
        pol_db = (
            await db.execute(
                select(GroupAppPolicy).where(
                    GroupAppPolicy.group_id == grp.id,
                    GroupAppPolicy.app_key == "roblox",
                )
            )
        ).scalar_one()
        pol_db.daily_limit_minutes = 30
        pol_db.is_manually_blocked = False
        pol_db.quota_bypassed_date = None
        await db.commit()

        unblk_quota = await unblock_group_app(
            db, fake_opn, initialized_db, grp.id, "roblox", actor="admin"  # type: ignore[arg-type]
        )
        await db.refresh(pol_db)
        assert pol_db.quota_bypassed_date == today_iso
        assert unblk_quota.group.app_policies[0].is_quota_bypassed is True
        assert unblk_quota.group.app_policies[0].effective_status == "allowed"
        _ = monkeypatch


@pytest.mark.asyncio
async def test_bug_p20_003_bonus_timer_clears_both_aliases_no_leak_and_clean_cancel(
    initialized_db: Settings,
) -> None:
    """Verify BUG-P20-003: Bonus clears YT+Roblox, Enable during Bonus doesn't leak Override,
    and Bonus cancel restores quotas without blindly blocking full internet."""
    session_factory = get_session_factory(initialized_db)
    wan_ips: set[str] = set()
    yt_ips: set[str] = {"192.168.1.50"}
    roblox_ips: set[str] = {"192.168.1.50"}

    class FakeOPN:
        async def list_blocked_alias_ips(self) -> list[str]:
            return sorted(wan_ips)

        async def add_ip_to_block_alias(self, ip: str) -> list[str]:
            wan_ips.add(ip)
            return sorted(wan_ips)

        async def remove_ip_from_block_alias(self, ip: str) -> list[str]:
            wan_ips.discard(ip)
            return sorted(wan_ips)

        async def kill_states_for_ip(self, ip: str) -> dict[str, str]:
            return {"result": "ok"}

        async def list_youtube_blocked_ips(self) -> list[str]:
            return sorted(yt_ips)

        async def add_ip_to_youtube_block_alias(self, ip: str) -> list[str]:
            yt_ips.add(ip)
            return sorted(yt_ips)

        async def remove_ip_from_youtube_block_alias(self, ip: str) -> list[str]:
            yt_ips.discard(ip)
            return sorted(yt_ips)

        async def sync_youtube_domains_alias(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
            return {"added_domains": [], "added_ips": []}

        async def ensure_app_block_aliases_exist(self, spec: Any) -> dict[str, Any]:
            return {"app_key": spec.app_key, "created_aliases": []}

        async def sync_app_domains_alias(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
            return {"added_domains": [], "added_ips": []}

        async def sync_app_asns_alias(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
            return {"updated": False}

        async def list_app_blocked_ips(self, spec: Any) -> list[str]:
            return sorted(roblox_ips)

        async def add_ip_to_app_block_alias(self, spec: Any, ip: str) -> list[str]:
            roblox_ips.add(ip)
            return sorted(roblox_ips)

        async def remove_ip_from_app_block_alias(self, spec: Any, ip: str) -> list[str]:
            roblox_ips.discard(ip)
            return sorted(roblox_ips)

    class FakeES:
        async def fetch_observed_youtube_domains(self, **_kw: Any) -> list[str]:
            return []

        async def fetch_observed_app_domains(self, *_a: Any, **_kw: Any) -> list[str]:
            return []

        async def fetch_group_analytics(self, **_kw: Any) -> dict[str, Any]:
            return {
                "application_usage": [
                    {"app_key": "youtube", "active_minutes": 90},
                    {"app_key": "roblox", "active_minutes": 90},
                ]
            }

    fake_opn = FakeOPN()
    fake_es = FakeES()

    async with session_factory() as db:
        dev = Device(
            mac_address="aa:bb:cc:dd:ee:99",
            ipv4_address="192.168.1.50",
            hostname="test-ipad",
            is_online=True,
            is_youtube_blocked=True,
            first_seen_at=utc_now(),
            last_seen_at=utc_now(),
        )
        db.add(dev)
        await db.commit()
        await db.refresh(dev)

        grp = await create_group(
            db,
            initialized_db,
            GroupCreateRequest(
                name="Bonus Test Group",
                device_ids=[dev.id],
                daily_youtube_limit_minutes=60,
                app_policies=[
                    GroupAppPolicyInput(
                        app_key="roblox",
                        is_enabled=True,
                        daily_limit_minutes=60,
                        is_manually_blocked=True,
                    )
                ],
            ),
            actor="admin",
        )
        db.add(
            DeviceAppState(
                device_id=dev.id,
                app_key="roblox",
                is_blocked=True,
                block_reason="manual",
                updated_at=utc_now(),
            )
        )
        await db.commit()

        # 1. Start Bonus Timer while BOTH YT and Roblox are blocked (Roblox manually disabled)
        ov = await start_group_override(
            db,
            fake_opn,  # type: ignore[arg-type]
            initialized_db,
            grp.id,
            TimerStartRequest(mode="bonus", duration_minutes=20),
            actor="admin",
        )
        assert yt_ips == set()
        assert roblox_ips == set()
        assert wan_ips == set()
        pol = (
            await db.execute(
                select(GroupAppPolicy).where(
                    GroupAppPolicy.group_id == grp.id,
                    GroupAppPolicy.app_key == "roblox",
                )
            )
        ).scalar_one()
        assert pol.is_manually_blocked is False
        assert pol.quota_bypassed_date is None

        grp_during = await get_group_by_id(db, initialized_db, grp.id)
        rblx_view = grp_during.app_policies[0]
        assert rblx_view.is_bonus_active is True
        assert rblx_view.effective_status == "allowed"
        assert rblx_view.is_quota_bypassed is False

        # 2. Selective Disable & Re-Enable DURING Bonus Time does NOT leak quota_bypassed_date
        await block_group_app(
            db, fake_opn, initialized_db, grp.id, "roblox", actor="admin"  # type: ignore[arg-type]
        )
        assert "192.168.1.50" in roblox_ips
        await unblock_group_app(
            db, fake_opn, initialized_db, grp.id, "roblox", actor="admin"  # type: ignore[arg-type]
        )
        await db.refresh(pol)
        assert roblox_ips == set()
        assert pol.quota_bypassed_date is None

        # 3. Cancel Bonus Timer: does NOT block full internet, and reconciles quotas back cleanly
        await cancel_override(
            db, fake_opn, initialized_db, ov.id, actor="admin", revert_state=True  # type: ignore[arg-type]
        )
        assert wan_ips == set()
        # Re-run reconcile with explicit exceeded today minutes (testing uses FakeES directly)
        await reconcile_schedules_and_policies(
            db,
            fake_opn,  # type: ignore[arg-type]
            initialized_db,
            es_client=fake_es,  # type: ignore[arg-type]
            group_today_youtube_minutes={grp.id: 90},
            group_today_app_minutes={(grp.id, "roblox"): 90},
        )
        assert "192.168.1.50" in yt_ips
        assert "192.168.1.50" in roblox_ips
        assert wan_ips == set()

        # 4. Clicking Enable OUTSIDE Bonus Time when quota is hit sets Override for today
        await unblock_group_app(
            db, fake_opn, initialized_db, grp.id, "roblox", actor="admin"  # type: ignore[arg-type]
        )
        await db.refresh(pol)
        assert pol.quota_bypassed_date == resolve_local_date_iso(initialized_db.tz)
        assert roblox_ips == set()
