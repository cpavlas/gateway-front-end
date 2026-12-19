"""Audit log querying, 90-day retention pruning, and JSON config backup/restore (Phase 7)."""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.app_registry import is_controllable_app_key
from app.models import (
    AuditLog,
    BlockedTarget,
    Device,
    DeviceGroup,
    DeviceGroupMembership,
    GroupAppPolicy,
    format_days_of_week,
    infer_audit_label,
    normalize_block_scope_type,
    normalize_block_target_type,
    normalize_block_target_value,
    normalize_group_color,
    normalize_mac_address,
    parse_days_of_week,
    utc_now,
    validate_daily_youtube_limit_minutes,
    validate_time_hhmm,
)
from app.models import (
    RecurringSchedule as Schedule,
)


class AuditLogItem(BaseModel):
    """Serialized audit log record."""

    id: int
    actor: str
    action: str
    audit_label: str = "SYSTEM"
    target: str
    status: str
    details: str
    created_at: str


class AuditLogListResponse(BaseModel):
    """Response payload for GET /api/v1/audit-logs."""

    total_count: int
    offset: int = 0
    limit: int = 50
    items: list[AuditLogItem]


class AuditLogPruneResponse(BaseModel):
    """Response payload for POST /api/v1/system/audit-logs/prune (`FB-P16-004`)."""

    deleted_count: int
    retention_days: int
    audit_label: str | None = None


class ConfigBackupDeviceItem(BaseModel):
    """Exported per-device metadata keyed by normalized MAC address."""

    mac_address: str
    display_name: str | None = None
    notes: str = ""
    is_protected: bool = False
    is_manually_blocked: bool = False
    is_youtube_blocked: bool = False
    is_archived: bool = False


class ConfigBackupGroupAppPolicyItem(BaseModel):
    """Exported per-group extensible application policy (`FB-P20-001`)."""

    app_key: str = Field(..., min_length=1, max_length=32)
    is_enabled: bool = True
    daily_limit_minutes: int | None = Field(default=None, ge=1, le=1440)
    is_manually_blocked: bool = False


class ConfigBackupGroupItem(BaseModel):
    """Exported device group/profile and member MAC addresses."""

    name: str = Field(..., min_length=1, max_length=128)
    description: str = ""
    color_badge: str = "indigo"
    icon: str = "users"
    daily_youtube_limit_minutes: int | None = Field(default=None, ge=1, le=1440)
    member_macs: list[str] = Field(default_factory=list)
    app_policies: list[ConfigBackupGroupAppPolicyItem] = Field(default_factory=list)


class ConfigBackupBlockedTargetItem(BaseModel):
    """Exported custom domain or ASN block rule (`FB-P18-001`)."""

    target_type: Literal["domain", "asn"]
    target_value: str
    scope_type: Literal["global", "device"] = "global"
    device_mac: str | None = None
    organization_name: str = ""
    reason: str = ""
    is_enabled: bool = True


class ConfigBackupScheduleItem(BaseModel):
    """Exported recurring schedule rule."""

    name: str = Field(..., min_length=1, max_length=128)
    description: str = ""
    target_type: Literal["device", "group"]
    device_mac: str | None = None
    group_name: str | None = None
    days_of_week: list[int]
    start_time: str
    end_time: str
    timezone: str = "America/Los_Angeles"
    block_mode: str = "internet"
    is_enabled: bool = True


class ConfigBackupPayload(BaseModel):
    """Portable JSON configuration snapshot (excludes all API keys and secrets)."""

    schema_version: str = "1.0"
    exported_at: str = Field(default_factory=lambda: utc_now().isoformat())
    devices: list[ConfigBackupDeviceItem] = Field(default_factory=list)
    groups: list[ConfigBackupGroupItem] = Field(default_factory=list)
    schedules: list[ConfigBackupScheduleItem] = Field(default_factory=list)
    blocked_targets: list[ConfigBackupBlockedTargetItem] = Field(default_factory=list)


class ConfigRestoreSummary(BaseModel):
    """Summary returned by POST /api/v1/system/restore."""

    devices_updated: int
    groups_upserted: int
    schedules_upserted: int
    blocked_targets_upserted: int = 0
    restored_at: str


def build_audit_log_item(row: AuditLog) -> AuditLogItem:
    """Convert an `AuditLog` ORM instance into an `AuditLogItem`."""
    resolved_label = infer_audit_label(
        row.action or "", getattr(row, "audit_label", None)
    )
    return AuditLogItem(
        id=row.id,
        actor=row.actor,
        action=row.action,
        audit_label=resolved_label,
        target=row.target or "",
        status=row.status or "success",
        details=row.details or "",
        created_at=row.created_at.isoformat(),
    )


def filter_and_paginate_audit_logs(
    rows: list[AuditLog],
    *,
    action_filter: str | None = None,
    audit_label_filter: str | None = None,
    search: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> AuditLogListResponse:
    """Sort, filter, and slice `AuditLog` rows in pure Python for deterministic test coverage."""
    sorted_rows = sorted(rows, key=lambda r: (r.created_at, r.id), reverse=True)
    filtered = sorted_rows
    if action_filter and action_filter.strip() and action_filter.strip().lower() != "all":
        act_q = action_filter.strip().lower()
        filtered = [
            r
            for r in filtered
            if act_q in (r.action or "").lower()
            or act_q == infer_audit_label(r.action or "", getattr(r, "audit_label", None)).lower()
        ]

    if (
        audit_label_filter
        and audit_label_filter.strip()
        and audit_label_filter.strip().lower() != "all"
    ):
        lbl_q = audit_label_filter.strip().upper()
        filtered = [
            r
            for r in filtered
            if infer_audit_label(r.action or "", getattr(r, "audit_label", None))
            == lbl_q
        ]

    if search and search.strip():
        q = search.strip().lower()
        filtered = [
            r
            for r in filtered
            if q in (r.actor or "").lower()
            or q in (r.action or "").lower()
            or q in infer_audit_label(r.action or "", getattr(r, "audit_label", None)).lower()
            or q in (r.target or "").lower()
            or q in (r.details or "").lower()
            or q in (r.status or "").lower()
        ]

    safe_limit = max(1, min(int(limit), 250))
    safe_offset = max(0, int(offset))
    sliced = filtered[safe_offset : safe_offset + safe_limit]
    items = [build_audit_log_item(r) for r in sliced]
    return AuditLogListResponse(
        total_count=len(filtered),
        offset=safe_offset,
        limit=safe_limit,
        items=items,
    )


def assemble_backup_payload(
    devices: list[Device],
    groups: list[DeviceGroup],
    memberships: list[DeviceGroupMembership],
    schedules: list[Schedule],
    blocked_targets: list[BlockedTarget] | None = None,
    group_app_policies: list[GroupAppPolicy] | None = None,
) -> ConfigBackupPayload:
    """Assemble a secret-free `ConfigBackupPayload` from SQLite ORM rows."""
    dev_by_id: dict[int, Device] = {d.id: d for d in devices}
    grp_by_id: dict[int, DeviceGroup] = {g.id: g for g in groups}

    backup_devices = [
        ConfigBackupDeviceItem(
            mac_address=d.mac_address,
            display_name=d.display_name,
            notes=d.notes or "",
            is_protected=bool(d.is_protected),
            is_manually_blocked=bool(d.is_manually_blocked),
            is_youtube_blocked=bool(getattr(d, "is_youtube_blocked", False)),
            is_archived=bool(getattr(d, "is_archived", False)),
        )
        for d in sorted(devices, key=lambda item: item.mac_address)
    ]

    macs_by_group: dict[int, list[str]] = {g.id: [] for g in groups}
    for m in memberships:
        dev = dev_by_id.get(m.device_id)
        if dev is not None and m.group_id in macs_by_group:
            macs_by_group[m.group_id].append(dev.mac_address)

    policies_by_group: dict[int, list[ConfigBackupGroupAppPolicyItem]] = {
        g.id: [] for g in groups
    }
    for pol in sorted(
        group_app_policies or [], key=lambda item: (item.group_id, item.app_key)
    ):
        if pol.group_id in policies_by_group:
            policies_by_group[pol.group_id].append(
                ConfigBackupGroupAppPolicyItem(
                    app_key=pol.app_key,
                    is_enabled=bool(pol.is_enabled),
                    daily_limit_minutes=pol.daily_limit_minutes,
                    is_manually_blocked=bool(pol.is_manually_blocked),
                )
            )

    backup_groups = [
        ConfigBackupGroupItem(
            name=g.name,
            description=g.description or "",
            color_badge=g.color_badge,
            icon=g.icon,
            daily_youtube_limit_minutes=getattr(g, "daily_youtube_limit_minutes", None),
            member_macs=sorted(set(macs_by_group.get(g.id, []))),
            app_policies=policies_by_group.get(g.id, []),
        )
        for g in sorted(groups, key=lambda item: item.name.lower())
    ]

    backup_schedules: list[ConfigBackupScheduleItem] = []
    for s in sorted(schedules, key=lambda item: item.name.lower()):
        target_dev = dev_by_id.get(s.device_id) if s.device_id is not None else None
        target_grp = grp_by_id.get(s.group_id) if s.group_id is not None else None
        target_type: Literal["device", "group"] = (
            "group" if s.target_type == "group" else "device"
        )
        backup_schedules.append(
            ConfigBackupScheduleItem(
                name=s.name,
                description=s.description or "",
                target_type=target_type,
                device_mac=target_dev.mac_address if target_dev else None,
                group_name=target_grp.name if target_grp else None,
                days_of_week=parse_days_of_week(s.days_of_week),
                start_time=s.start_time,
                end_time=s.end_time,
                timezone=s.timezone,
                block_mode=(
                    str(getattr(s, "block_mode", "internet")).strip().lower()
                    if is_controllable_app_key(
                        str(getattr(s, "block_mode", "internet")).strip().lower()
                    )
                    else "internet"
                ),
                is_enabled=bool(s.is_enabled),
            )
        )

    backup_blocks: list[ConfigBackupBlockedTargetItem] = []
    for bt in sorted(
        blocked_targets or [],
        key=lambda item: (item.target_type, item.target_value, item.scope_type),
    ):
        bt_dev = dev_by_id.get(bt.device_id) if bt.device_id is not None else None
        b_type: Literal["domain", "asn"] = "asn" if bt.target_type == "asn" else "domain"
        b_scope: Literal["global", "device"] = (
            "device" if bt.scope_type == "device" else "global"
        )
        backup_blocks.append(
            ConfigBackupBlockedTargetItem(
                target_type=b_type,
                target_value=bt.target_value,
                scope_type=b_scope,
                device_mac=bt_dev.mac_address if bt_dev else None,
                organization_name=bt.organization_name or "",
                reason=bt.reason or "",
                is_enabled=bool(bt.is_enabled),
            )
        )

    return ConfigBackupPayload(
        schema_version="1.0",
        exported_at=utc_now().isoformat(),
        devices=backup_devices,
        groups=backup_groups,
        schedules=backup_schedules,
        blocked_targets=backup_blocks,
    )


def prepare_restored_devices(
    existing_devices: list[Device],
    backup_devices: list[ConfigBackupDeviceItem],
    now: datetime,
) -> tuple[dict[str, Device], list[Device], int]:
    """Synchronously reconcile `ConfigBackupDeviceItem` rows against existing `Device` objects."""
    dev_by_mac: dict[str, Device] = {d.mac_address: d for d in existing_devices}
    new_devices: list[Device] = []
    updated_count = 0
    for item in backup_devices:
        mac = normalize_mac_address(item.mac_address)
        dev = dev_by_mac.get(mac)
        if dev is None:
            dev = Device(
                mac_address=mac,
                display_name=item.display_name,
                notes=item.notes or "",
                is_protected=bool(item.is_protected),
                is_manually_blocked=bool(item.is_manually_blocked),
                is_youtube_blocked=bool(item.is_youtube_blocked),
                is_archived=bool(item.is_archived),
                first_seen_at=now,
                last_seen_at=now,
                updated_at=now,
            )
            dev_by_mac[mac] = dev
            new_devices.append(dev)
        else:
            dev.display_name = item.display_name
            dev.notes = item.notes or ""
            dev.is_protected = bool(item.is_protected)
            dev.is_manually_blocked = bool(item.is_manually_blocked)
            dev.is_youtube_blocked = bool(item.is_youtube_blocked)
            dev.is_archived = bool(item.is_archived)
            dev.updated_at = now
        updated_count += 1
    return dev_by_mac, new_devices, updated_count


def prepare_restored_groups(
    existing_groups: list[DeviceGroup],
    backup_groups: list[ConfigBackupGroupItem],
    now: datetime,
) -> tuple[dict[str, DeviceGroup], list[DeviceGroup], int]:
    """Synchronously reconcile `ConfigBackupGroupItem` rows against existing `DeviceGroup` rows."""
    grp_by_name: dict[str, DeviceGroup] = {g.name.lower(): g for g in existing_groups}
    new_groups: list[DeviceGroup] = []
    upserted_count = 0
    for g_item in backup_groups:
        clean_name = g_item.name.strip()
        clean_color = normalize_group_color(g_item.color_badge)
        clean_icon = (g_item.icon or "users").strip().lower() or "users"
        clean_yt_limit = validate_daily_youtube_limit_minutes(
            getattr(g_item, "daily_youtube_limit_minutes", None)
        )
        grp = grp_by_name.get(clean_name.lower())
        if grp is None:
            grp = DeviceGroup(
                name=clean_name,
                description=g_item.description or "",
                color_badge=clean_color,
                icon=clean_icon,
                daily_youtube_limit_minutes=clean_yt_limit,
                created_at=now,
                updated_at=now,
            )
            grp_by_name[clean_name.lower()] = grp
            new_groups.append(grp)
        else:
            grp.name = clean_name
            grp.description = g_item.description or ""
            grp.color_badge = clean_color
            grp.icon = clean_icon
            grp.daily_youtube_limit_minutes = clean_yt_limit
            grp.updated_at = now
        upserted_count += 1
    return grp_by_name, new_groups, upserted_count


def prepare_restored_blocked_targets(
    existing_blocks: list[BlockedTarget],
    backup_blocks: list[ConfigBackupBlockedTargetItem],
    dev_by_mac: dict[str, Device],
    now: datetime,
) -> tuple[list[BlockedTarget], int]:
    """Synchronously reconcile `ConfigBackupBlockedTargetItem` rows against SQLite rows."""
    by_key: dict[tuple[str, str, str, int | None], BlockedTarget] = {
        (b.target_type, b.target_value, b.scope_type, b.device_id): b
        for b in existing_blocks
    }
    new_blocks: list[BlockedTarget] = []
    upserted_count = 0
    for item in backup_blocks:
        t_type = normalize_block_target_type(item.target_type)
        t_val = normalize_block_target_value(t_type, item.target_value)
        s_type = normalize_block_scope_type(item.scope_type)
        target_dev_id: int | None = None
        if s_type == "device":
            if not item.device_mac:
                continue
            dev = dev_by_mac.get(normalize_mac_address(item.device_mac))
            if dev is None:
                continue
            target_dev_id = dev.id

        key = (t_type, t_val, s_type, target_dev_id)
        existing = by_key.get(key)
        if existing is None:
            row = BlockedTarget(
                target_type=t_type,
                target_value=t_val,
                scope_type=s_type,
                device_id=target_dev_id,
                organization_name=item.organization_name or "",
                reason=item.reason or "",
                is_enabled=bool(item.is_enabled),
                created_at=now,
                updated_at=now,
            )
            by_key[key] = row
            new_blocks.append(row)
        else:
            existing.organization_name = item.organization_name or ""
            existing.reason = item.reason or ""
            existing.is_enabled = bool(item.is_enabled)
            existing.updated_at = now
        upserted_count += 1
    return new_blocks, upserted_count


def prepare_restored_schedules(
    existing_schedules: list[Schedule],
    backup_schedules: list[ConfigBackupScheduleItem],
    dev_by_mac: dict[str, Device],
    grp_by_name: dict[str, DeviceGroup],
    now: datetime,
) -> tuple[list[Schedule], int]:
    """Synchronously reconcile `ConfigBackupScheduleItem` rows against existing `Schedule` rows."""
    sched_by_name: dict[str, Schedule] = {s.name.lower(): s for s in existing_schedules}
    new_schedules: list[Schedule] = []
    upserted_count = 0
    for s_item in backup_schedules:
        clean_sched_name = s_item.name.strip()
        days_csv = format_days_of_week(s_item.days_of_week)
        start_hhmm = validate_time_hhmm(s_item.start_time)
        end_hhmm = validate_time_hhmm(s_item.end_time)

        target_dev_id: int | None = None
        target_grp_id: int | None = None
        if s_item.target_type == "device" and s_item.device_mac:
            t_dev = dev_by_mac.get(normalize_mac_address(s_item.device_mac))
            if t_dev is not None:
                target_dev_id = t_dev.id
        elif s_item.target_type == "group" and s_item.group_name:
            t_grp = grp_by_name.get(s_item.group_name.strip().lower())
            if t_grp is not None:
                target_grp_id = t_grp.id

        if target_dev_id is None and target_grp_id is None:
            continue

        raw_mode = str(s_item.block_mode or "internet").strip().lower()
        sched_mode = raw_mode if is_controllable_app_key(raw_mode) else "internet"
        sched = sched_by_name.get(clean_sched_name.lower())
        if sched is None:
            sched = Schedule(
                name=clean_sched_name,
                description=s_item.description or "",
                target_type=s_item.target_type,
                device_id=target_dev_id,
                group_id=target_grp_id,
                block_mode=sched_mode,
                days_of_week=days_csv,
                start_time=start_hhmm,
                end_time=end_hhmm,
                timezone=s_item.timezone or "America/Los_Angeles",
                is_enabled=bool(s_item.is_enabled),
                created_at=now,
                updated_at=now,
            )
            sched_by_name[clean_sched_name.lower()] = sched
            new_schedules.append(sched)
        else:
            sched.description = s_item.description or ""
            sched.target_type = s_item.target_type
            sched.device_id = target_dev_id
            sched.group_id = target_grp_id
            sched.block_mode = sched_mode
            sched.days_of_week = days_csv
            sched.start_time = start_hhmm
            sched.end_time = end_hhmm
            sched.timezone = s_item.timezone or "America/Los_Angeles"
            sched.is_enabled = bool(s_item.is_enabled)
            sched.updated_at = now
        upserted_count += 1
    return new_schedules, upserted_count


async def prune_old_audit_logs(db: AsyncSession, retention_days: int = 90) -> int:
    """Delete audit log rows older than `retention_days`."""
    cutoff = utc_now() - timedelta(days=max(1, int(retention_days)))
    result = await db.execute(delete(AuditLog).where(AuditLog.created_at < cutoff))
    await db.commit()
    return int(getattr(result, "rowcount", 0) or 0)


async def prune_audit_logs_by_criteria(
    db: AsyncSession,
    *,
    retention_days: int = 7,
    audit_label: str | None = "PERFORMANCE_ANALYSIS",
    actor: str = "admin",
) -> AuditLogPruneResponse:
    """Prune audit logs older than `retention_days` (optionally scoped by `audit_label`)."""
    safe_days = max(0, min(int(retention_days), 3650))
    cutoff = utc_now() - timedelta(days=safe_days)
    conditions: list[object] = []
    if safe_days > 0:
        conditions.append(AuditLog.created_at < cutoff)

    clean_label = (audit_label or "").strip().upper() or None
    if clean_label and clean_label != "ALL":
        if clean_label == "PERFORMANCE_ANALYSIS":
            conditions.append(
                or_(
                    AuditLog.audit_label == clean_label,
                    AuditLog.action.like("performance.%"),
                )
            )
        else:
            conditions.append(AuditLog.audit_label == clean_label)
    else:
        clean_label = None

    stmt = delete(AuditLog)
    if conditions:
        stmt = stmt.where(*conditions)  # type: ignore[arg-type]
    result = await db.execute(stmt)
    deleted_count = int(getattr(result, "rowcount", 0) or 0)
    db.add(
        AuditLog(
            actor=actor,
            action="audit.prune",
            audit_label="SYSTEM",
            target=clean_label or "all_logs",
            status="success",
            details=(
                f"Pruned {deleted_count} audit log record(s) "
                f"(label={clean_label or 'ALL'}, retention_days={safe_days})."
            ),
        )
    )
    await db.commit()
    return AuditLogPruneResponse(
        deleted_count=deleted_count,
        retention_days=safe_days,
        audit_label=clean_label,
    )


async def list_audit_logs(
    db: AsyncSession,
    *,
    action_filter: str | None = None,
    audit_label_filter: str | None = None,
    search: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> AuditLogListResponse:
    """Prune expired (>90d) audit logs and return filtered/paginated audit history."""
    await prune_old_audit_logs(db, retention_days=90)
    rows = list((await db.execute(select(AuditLog))).scalars().all())
    return filter_and_paginate_audit_logs(
        rows,
        action_filter=action_filter,
        audit_label_filter=audit_label_filter,
        search=search,
        offset=offset,
        limit=limit,
    )


async def export_configuration_backup(db: AsyncSession) -> ConfigBackupPayload:
    """Export device metadata, groups, schedules, and custom blocks into JSON."""
    devices = list((await db.execute(select(Device))).scalars().all())
    groups = list((await db.execute(select(DeviceGroup))).scalars().all())
    memberships = list((await db.execute(select(DeviceGroupMembership))).scalars().all())
    schedules = list((await db.execute(select(Schedule))).scalars().all())
    blocked_targets = list((await db.execute(select(BlockedTarget))).scalars().all())
    group_app_policies = list((await db.execute(select(GroupAppPolicy))).scalars().all())
    return assemble_backup_payload(
        devices,
        groups,
        memberships,
        schedules,
        blocked_targets=blocked_targets,
        group_app_policies=group_app_policies,
    )


async def restore_configuration_backup(
    db: AsyncSession,
    payload: ConfigBackupPayload,
    *,
    actor: str,
) -> ConfigRestoreSummary:
    """Idempotently restore devices, groups, schedules, and custom blocks from backup."""
    now = utc_now()
    existing_devices = list((await db.execute(select(Device))).scalars().all())
    dev_by_mac, new_devices, devices_updated = prepare_restored_devices(
        existing_devices, payload.devices, now
    )
    for d in new_devices:
        db.add(d)
    await db.flush()

    existing_groups = list((await db.execute(select(DeviceGroup))).scalars().all())
    grp_by_name, new_groups, groups_upserted = prepare_restored_groups(
        existing_groups, payload.groups, now
    )
    for g in new_groups:
        db.add(g)
    await db.flush()

    for g_item in payload.groups:
        grp = grp_by_name.get(g_item.name.strip().lower())
        if grp is None:
            continue
        await db.execute(
            delete(DeviceGroupMembership).where(DeviceGroupMembership.group_id == grp.id)
        )
        for raw_mac in set(g_item.member_macs):
            member_dev = dev_by_mac.get(normalize_mac_address(raw_mac))
            if member_dev is not None:
                db.add(
                    DeviceGroupMembership(
                        group_id=grp.id,
                        device_id=member_dev.id,
                        created_at=now,
                    )
                )
        if g_item.app_policies:
            await db.execute(
                delete(GroupAppPolicy).where(GroupAppPolicy.group_id == grp.id)
            )
            for p_item in g_item.app_policies:
                app_k = p_item.app_key.strip().lower()
                if not is_controllable_app_key(app_k):
                    continue
                db.add(
                    GroupAppPolicy(
                        group_id=grp.id,
                        app_key=app_k,
                        is_enabled=bool(p_item.is_enabled),
                        daily_limit_minutes=p_item.daily_limit_minutes,
                        is_manually_blocked=bool(p_item.is_manually_blocked),
                        created_at=now,
                        updated_at=now,
                    )
                )

    existing_schedules = list((await db.execute(select(Schedule))).scalars().all())
    new_schedules, schedules_upserted = prepare_restored_schedules(
        existing_schedules, payload.schedules, dev_by_mac, grp_by_name, now
    )
    for s in new_schedules:
        db.add(s)

    existing_blocks = list((await db.execute(select(BlockedTarget))).scalars().all())
    new_blocks, blocks_upserted = prepare_restored_blocked_targets(
        existing_blocks, payload.blocked_targets, dev_by_mac, now
    )
    for bt in new_blocks:
        db.add(bt)

    db.add(
        AuditLog(
            actor=actor,
            action="system.restore",
            target="configuration_backup",
            status="success",
            details=(
                f"Restored {devices_updated} devices, {groups_upserted} groups, "
                f"{schedules_upserted} schedules, and {blocks_upserted} custom block rules."
            ),
        )
    )
    await db.commit()
    return ConfigRestoreSummary(
        devices_updated=devices_updated,
        groups_upserted=groups_upserted,
        schedules_upserted=schedules_upserted,
        blocked_targets_upserted=blocks_upserted,
        restored_at=now.isoformat(),
    )


_UPSTREAM_ERROR_DEDUP: dict[tuple[str, str], float] = {}
_UPSTREAM_ERROR_DEDUP_SECONDS = 60.0


def clear_upstream_error_dedup_cache() -> None:
    """Clear the 60-second upstream error deduplication cache (used in unit tests)."""
    _UPSTREAM_ERROR_DEDUP.clear()


def _should_record_upstream_error(
    service: Literal["elasticsearch", "opnsense"],
    operation: str,
) -> bool:
    """Return True if `(service, operation)` has not been logged within the last 60 seconds."""
    now_mono = time.monotonic()
    dedup_key = (service, operation)
    last_logged = _UPSTREAM_ERROR_DEDUP.get(dedup_key)
    if last_logged is not None and (now_mono - last_logged) < _UPSTREAM_ERROR_DEDUP_SECONDS:
        return False
    _UPSTREAM_ERROR_DEDUP[dedup_key] = now_mono
    return True


async def record_upstream_error_audit_log(
    db: AsyncSession,
    *,
    service: Literal["elasticsearch", "opnsense"],
    operation: str,
    error_message: str,
    actor: str = "system",
) -> bool:
    """Record a deduplicated DIAGNOSTIC_ERROR audit log entry for runtime upstream failures.

    Suppresses duplicate logs for the same `(service, operation)` within 60 seconds so burst
    requests during an outage do not flood SQLite (`BUG-P11-001`).
    """
    if not _should_record_upstream_error(service, operation):
        return False
    try:
        db.add(
            AuditLog(
                actor=actor,
                action=f"upstream.{service}.error",
                audit_label="DIAGNOSTIC_ERROR",
                target=operation,
                status="failed",
                details=str(error_message)[:500],
            )
        )
        await db.commit()
        return True
    except Exception:
        return False


_PERFORMANCE_LOG_DEDUP: dict[tuple[str, str], float] = {}
_PERFORMANCE_CACHE_HIT_DEDUP_SECONDS = 30.0


def clear_performance_analysis_dedup_cache() -> None:
    """Clear the performance analysis deduplication cache (used in unit tests)."""
    _PERFORMANCE_LOG_DEDUP.clear()


def _should_record_performance_analysis(
    view: str,
    window: str,
    *,
    cache_hit: bool,
    force_refresh: bool = False,
) -> bool:
    """Determine whether to persist a `PERFORMANCE_ANALYSIS` window load-time audit entry.

    Always records live Elasticsearch queries (`cache_hit=False`) and explicit manual
    refreshes (`force_refresh=True`), and deduplicates repeated warm-cache polls for the
    same `(view, window)` within 30 seconds so switching windows (`1h`, `24h`, `7d`, `30d`)
    is always tracked without flooding SQLite during 5s auto-refresh (`FB-P13-001`).
    """
    now_mono = time.monotonic()
    dedup_key = (view, window)
    if force_refresh or not cache_hit:
        _PERFORMANCE_LOG_DEDUP[dedup_key] = now_mono
        return True
    last_logged = _PERFORMANCE_LOG_DEDUP.get(dedup_key)
    if (
        last_logged is not None
        and (now_mono - last_logged) < _PERFORMANCE_CACHE_HIT_DEDUP_SECONDS
    ):
        return False
    _PERFORMANCE_LOG_DEDUP[dedup_key] = now_mono
    return True


def format_performance_analysis_details(
    *,
    window: str,
    elapsed_ms: float,
    cache_hit: bool,
    force_refresh: bool = False,
    total_events: int = 0,
) -> tuple[str, str]:
    """Build `(status, details)` for a `PERFORMANCE_ANALYSIS` audit log entry."""
    source_str = (
        "forced live ES refresh"
        if force_refresh
        else ("warm cache" if cache_hit else "live ES query")
    )
    status_val = "warning" if elapsed_ms >= 5000.0 else "success"
    details_str = (
        f"Window {window} loaded in {elapsed_ms:.1f} ms "
        f"({source_str}, {int(total_events):,} events)."
    )
    return status_val, details_str


async def record_performance_analysis_audit_log(
    db: AsyncSession,
    *,
    view: str,
    window: str,
    elapsed_ms: float,
    cache_hit: bool,
    force_refresh: bool = False,
    total_events: int = 0,
    actor: str = "system",
) -> bool:
    """Persist a `PERFORMANCE_ANALYSIS` audit log entry tracking window load latency."""
    if not _should_record_performance_analysis(
        view,
        window,
        cache_hit=cache_hit,
        force_refresh=force_refresh,
    ):
        return False
    status_val, details_str = format_performance_analysis_details(
        window=window,
        elapsed_ms=elapsed_ms,
        cache_hit=cache_hit,
        force_refresh=force_refresh,
        total_events=total_events,
    )
    try:
        db.add(
            AuditLog(
                actor=actor,
                action=f"performance.{view}",
                audit_label="PERFORMANCE_ANALYSIS",
                target=f"{view}:{window}",
                status=status_val,
                details=details_str[:500],
            )
        )
        await db.commit()
        return True
    except Exception:
        return False


