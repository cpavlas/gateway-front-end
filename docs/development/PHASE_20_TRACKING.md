# Phase 20 Execution & Checkpoint Tracker (`PHASE_20_TRACKING.md`)

> **Phase 20 Goal (`v1.3.3`):** Deliver **Extensible Group Application Controls & Roblox Tracker (`FB-P20-001`)** using a declarative App Control Registry, normalized SQLite policy tables, least-privilege OPNsense per-app aliases (`gateway_roblox_blocked_devices`, `gateway_roblox_domains`, `gateway_roblox_asns` with `AS22697`), calibrated Elasticsearch active-gameplay telemetry, group-scoped inline Enable/Disable pills (no global Roblox button), and dynamic schedule enforcement scopes — while preserving existing YouTube behavior unchanged.

---

## 1. Phase Objectives & Scheduled Backlog Items

### Locked Design Decisions (`FB-P20-001`)
- **A1 — Declarative App Control Registry + Normalized Tables:** Centralize controllable app definitions in `backend/app/core/app_registry.py` and persist group/device policies in normalized SQLite tables (`group_app_policies`, `device_app_states`). Adding future controllable apps requires adding one registry entry (+ static OPNsense rule if blocking).
- **B1 — Least-Privilege Per-App OPNsense Aliases:** Keep `svc_gateway_ui`'s existing 7 privileges unchanged (no `Firewall: Rules: Edit`). Backend auto-creates and syncs `gateway_roblox_blocked_devices` (`Host(s)`), `gateway_roblox_domains` (`Host(s)` with ES subdomain harvesting), and `gateway_roblox_asns` (`BGP ASN` containing `22697`), invoking `kill_states_for_ip` on block transitions. Admin adds static LAN `Reject` rule(s) documented in `docs/API_KEYS_SETUP.md` (Step 1G).
- **3a — Group-Scoped UI (No Global Roblox Button):** Do **not** add any global Roblox button to device rows or every group card toolbar. Groups that opt into Roblox (or future apps) render a compact **App Policy Pill** (`Roblox: 35m / 60m`, `Blocked (Quota)`, `Blocked (Schedule)`, `Disabled`) with an inline clickable **Enable / Disable** toggle, alongside full editing inside `GroupFormModal.tsx`.
- **4a — Existing Bonus Timers:** Active Bonus Timers continue lifting all active app quotas and schedules (YouTube + Roblox + Internet) uniformly.
- **5 — YouTube Backward Compatibility:** Keep YouTube's existing global quick-toggle buttons, endpoints, and SQLite columns (`is_youtube_blocked`, `daily_youtube_limit_minutes`) intact and working identically while extending the policy and schedule engine cleanly for controllable apps.

### Verified Live Roblox Telemetry Calibration (24h & 30d ES Audit)
- **Active Gameplay vs. Idle Launcher Noise:** 24h hourly Elasticsearch calibration confirmed that idle Roblox browser/launcher sessions produce heavy background DNS traffic (`clientsettingscdn.roblox.com`, `clientsettings.roblox.com`, `ecsv2.roblox.com`, `tracing.roblox.com`, `ephemeralcounters.api.roblox.com`, `notifications.roblox.com`, `lms.roblox.com`, `realtime-signalr.roblox.com`, `apis.roblox.com`) with **0** `AS22697` or asset/gamejoin activity.
- **Active Signal Filter:** Combining `destination.as.number == 22697` (`event.action == pass`, TCP `443` + UDP `3478` + UDP `49152–65535`), `rbxcdn.com`, and active gameplay/asset domains (`gamejoin.roblox.com`, `assetdelivery.roblox.com`, `contentdelivery.roblox.com`, `voice.roblox.com`, `thumbnails.roblox.com`, `games.roblox.com`) while excluding the background noise list over 5m active slots (`min_doc_count >= 5`) eliminates idle-tab inflation while accurately measuring gameplay time.
- **30d Network Profile:** `AS22697` (`Roblox`) accounts for `174,296` firewall events (`90,397` UDP including STUN/voice `3478` & dynamic game ports `49152–65535`; `81,976` TCP `443`), reinforcing the need for **both** `AS22697` and domain alias blocking (Option B1).

### Scheduled Deliverables
- [x] **`FB-P20-001` — Declarative App Control Registry & Normalized SQLite Models:**
  - Create `backend/app/core/app_registry.py` declaring controllable apps (`youtube`, `roblox`) with metadata (`app_key`, `display_name`, `show_global_quick_toggle`, `device_alias`, `domains_alias`, `asns_alias`, `default_domains`, `allowed_domain_suffixes`, `default_asns`, `noise_domains`, `harvest_observed_domains`).
  - Add `GroupAppPolicy` (`group_app_policies`: `group_id`, `app_key`, `is_enabled`, `daily_limit_minutes`, `is_manually_blocked`, timestamps) and `DeviceAppState` (`device_app_states`: `device_id`, `app_key`, `is_blocked`, `block_reason`, `updated_at`) in `backend/app/models/__init__.py`.
  - Include `app_policies` in `audit_and_backup_service.py` backup/restore payloads (backward-compatible with older backups).
- [x] **`FB-P20-001` — Calibrated Roblox ES Telemetry & Generic Domain Harvester:**
  - Add `"roblox"` to `ALL_TELEMETRY_APP_KEYS` (`backend/app/config.py`) and `_APP_USAGE_CATALOG` (`backend/app/clients/elasticsearch.py`) using the calibrated active-gameplay filter (`AS22697` pass + `rbxcdn.com` + active gameplay/asset domains, excluding idle noise domains).
  - Generalize `fetch_observed_youtube_domains()` into `fetch_observed_app_domains(app_key, ...)` (keeping `fetch_observed_youtube_domains()` as a backward-compatible wrapper) with global cap `1000`.
- [x] **`FB-P20-001` — Generic OPNsense App Alias Engine & Documentation:**
  - Add generic per-app alias helpers in `backend/app/clients/opnsense.py`: `ensure_app_block_aliases_exist(app_spec)`, `sync_app_domains_alias(app_spec, ...)`, `sync_app_asns_alias(app_spec, ...)`, `list_app_blocked_ips(app_spec)`, `add_ip_to_app_block_alias(app_spec, ip)` (with `kill_states_for_ip`), and `remove_ip_from_app_block_alias(app_spec, ip)`.
  - Preserve existing YouTube alias methods cleanly (delegating or keeping exact existing behavior).
  - Document **Step 1G: Enable Selective Roblox Blocking on OPNsense** (`gateway_roblox_blocked_devices`, `gateway_roblox_domains`, `gateway_roblox_asns` + static LAN `Reject` rule(s)) in `docs/API_KEYS_SETUP.md`.
- [x] **`FB-P20-001` — Generalized Group Policy, Schedule, Timer & Reconciliation Engine:**
  - Extend `group_service.py` & `api/groups.py`:
    - Return `app_policies` (including `today_minutes`, `daily_limit_minutes`, `is_enabled`, `is_manually_blocked`, `is_quota_reached`, `effective_status`, `block_reason`) on `GroupResponse`.
    - Accept `app_policies` updates in `POST /api/v1/groups` and `PATCH /api/v1/groups/{group_id}` (auto-unblocking when limits are cleared/raised or policies disabled).
    - Add `POST /api/v1/groups/{group_id}/apps/{app_key}/block` and `/unblock` endpoints (triggering OPNsense alias sync + `kill_states_for_ip` + audit log).
  - Extend `schedule_service.py` & `api/schedules.py`:
    - Allow `block_mode` to accept `"internet"`, `"youtube"`, `"roblox"`, or any registered controllable `app_key`.
    - Reconcile per-app schedules, daily group quotas, manual group app disables, Bonus Timer overrides (Option 4a), and observed domain harvesting + `kill_states_for_ip` inside the 60s reconciler loop.
  - Expose controllable app metadata via `GET /api/v1/system/controllable-apps` (or include in existing config/settings response) so frontend forms dynamically list registered apps.
- [x] **`FB-P20-001` — Frontend Group Policies, Inline Toggle Pill, Dynamic Schedules & Analytics:**
  - Update `frontend/src/api/client.ts` types and API helpers for `GroupAppPolicy`, `ControllableAppMeta`, dynamic `ScheduleBlockMode`, and `roblox` in `AppUsageKey`.
  - Update `GroupFormModal.tsx` with an extensible **Application Tracking & Daily Limits** section listing registered controllable apps (enabling/disabling tracking, daily time limit preset + custom minutes, and manual Enable/Disable switch), keeping YouTube quota synced seamlessly.
  - Update `DevicesPage.tsx`: render **zero** global Roblox buttons on device rows or unconfigured group cards; for groups opting into Roblox (or future apps), render a compact **App Policy Pill** showing usage/quota/block reason with a clickable inline **Enable / Disable** toggle (Option 3a).
  - Update `ScheduleFormModal.tsx` and `SchedulesPage.tsx` with a dynamic scope picker populated from registered controllable apps (`Full Internet`, `YouTube Only`, `Roblox Only`, etc.).
  - Update `AnalyticsPage.tsx` and Device/Group Analytics drawers to recognize `roblox` as a first-class telemetry app card (opt-in via existing `enabled_telemetry_apps` / **Configure Apps** modal).

---

## 2. Mermaid Workflow & Checkpoint Progress

```mermaid
flowchart TD
    G1["🛑 GATE 1: Pre-Phase Planning & Backlog Review<br/>(docs/development/PHASE_20_TRACKING.md)<br/>[STATUS: COMPLETE]"] --> S1["Step 20.1: Backend Registry, Models, ES Telemetry & OPNsense Alias Engine<br/>• app_registry.py + GroupAppPolicy / DeviceAppState<br/>• Calibrated Roblox ES telemetry + fetch_observed_app_domains<br/>• Generic OPNsense app alias helpers + docs/API_KEYS_SETUP.md Step 1G"]
    S1 --> S2["Step 20.2: Backend Policy Engine, APIs, Backup/Restore & Tests<br/>• group_service, schedule_service, timer_service, groups/schedules/system APIs<br/>• audit_and_backup_service app_policies support<br/>• ruff + mypy + pytest >= 85% coverage"]
    S2 --> S3["Step 20.3: Frontend Group App Policies, Dynamic Schedules & Analytics<br/>• GroupFormModal extensible controls + DevicesPage inline toggle pill<br/>• ScheduleFormModal / SchedulesPage dynamic scope picker + Roblox analytics card<br/>• tsc -b + vite build + vitest >= 85% coverage"]
    S3 --> G2["🛑 GATE 2: Step 20.4 — Version Bump (v1.3.3), Build & Live Validation<br/>• Bump version to 1.3.3<br/>• Rebuild Docker container & run live API/alias smoke check<br/>• Create docs/development/Validation/PHASE20-Verify.md<br/>[STATUS: COMPLETE]"]
    G2 --> G3["🛑 GATE 3: Step 20.5 — Exit Report, Merge, Tag v1.3.3 & Push<br/>• Log feedback & bugs, update PHASE_EXIT_REPORTS.md & PLAN.md<br/>• Commit v1.3.3, merge --no-ff to main, tag v1.3.3 & push<br/>[STATUS: COMPLETE — v1.3.3 RELEASED]"]
```

| Checkpoint | Target Description | Status |
| :--- | :--- | :--- |
| **`CP-20.1`** | Backend foundation: `app_registry.py`, `GroupAppPolicy` & `DeviceAppState` models, calibrated Roblox ES telemetry & `fetch_observed_app_domains()`, generic OPNsense app alias helpers, and `docs/API_KEYS_SETUP.md` Step 1G. | `[x] Complete` |
| **`CP-20.2`** | Backend policy engine & APIs: generalized `group_service.py` / `schedule_service.py` / `timer_service.py` reconciliation, `/groups/{id}/apps/{app_key}/{block,unblock}`, `GET /api/v1/system/controllable-apps`, backup/restore support, `ruff` + `mypy` + `pytest >= 85%`. | `[x] Complete` (`164 passed`, `86%` cov, `0` ruff/mypy) |
| **`CP-20.3`** | Frontend UX: `client.ts` types/APIs, `GroupFormModal.tsx` extensible app policies, `DevicesPage.tsx` inline opt-in app policy pill (zero global Roblox button), `ScheduleFormModal.tsx` / `SchedulesPage.tsx` dynamic scope selector, `AnalyticsPage.tsx` Roblox card support, `vitest >= 85%` + `npm run build`. | `[x] Complete` (`12` files / `55 passed`, `87.08%` Stmts / `87.88%` Lines) |
| **`CP-20.4`** | Gate 2: bump version to `1.3.3` across backend & frontend, rebuild Docker container, run live health/alias/telemetry smoke checks, and create `docs/development/Validation/PHASE20-Verify.md`. | `[x] Complete` (`v1.3.3` container healthy on `:8080`; all 5 sections `[PASS]`) |
| **`CP-20.5`** | Gate 3: process user feedback from `PHASE20-Verify.md`, update `FEATURE_BACKLOG.md`, `TEST_AND_BUG_LOG.md`, `PHASE_EXIT_REPORTS.md`, and `PLAN.md`, merge `v1.3.3` to `main`, tag `v1.3.3`, and push. | `[x] Complete` (`v1.3.3` merged to `main`, tagged, and pushed) |

---

## 3. Detailed Step-by-Step Breakdown

### Step 20.1 — Backend Registry, Models, ES Telemetry & OPNsense Alias Engine (`CP-20.1`)
- **Files to Create / Modify:**
  - `backend/app/core/app_registry.py` *(new)* — declarative `ControllableAppSpec` dataclass & registry dict (`youtube`, `roblox`), helper lookups (`get_controllable_app`, `list_controllable_apps`, `is_controllable_app_key`).
  - `backend/app/models/__init__.py` — add `GroupAppPolicy`, `DeviceAppState`, `validate_daily_app_limit_minutes()`, and `APP_CONTROL` audit label (keeping `YOUTUBE_CONTROL` intact).
  - `backend/app/config.py` — add `"roblox"` to `ALL_TELEMETRY_APP_KEYS` and optional env overrides if needed (default alias names in registry).
  - `backend/app/clients/elasticsearch.py` — add `"roblox"` to `_APP_USAGE_CATALOG` with calibrated active-gameplay filter (`AS22697` pass + `rbxcdn.com` + active gameplay/asset domains, excluding idle noise domains); add `build_observed_app_domains_query()` / `fetch_observed_app_domains(app_key, ...)` delegating from YouTube wrapper.
  - `backend/app/clients/opnsense.py` — add `ensure_app_block_aliases_exist()`, `sync_app_domains_alias()`, `sync_app_asns_alias()`, `list_app_blocked_ips()`, `add_ip_to_app_block_alias()`, and `remove_ip_from_app_block_alias()` (reusing `is_global_public_ipv4()`, `plan_youtube_domains_alias_sync()` generalized, and `kill_states_for_ip()`).
  - `docs/API_KEYS_SETUP.md` — add **Step 1G** documenting `gateway_roblox_blocked_devices`, `gateway_roblox_domains`, `gateway_roblox_asns` (`22697`), and the static LAN `Reject` rule(s).
- **Verification Criteria:**
  - Unit tests covering registry lookups, model validators, Roblox ES query structure (noise exclusion + `AS22697` inclusion), and OPNsense alias create/sync/scrub/kill_states flows.

### Step 20.2 — Backend Policy Engine, APIs, Backup/Restore & Quality Gate (`CP-20.2`)
- **Files to Modify:**
  - `backend/app/services/group_service.py` — resolve today's active minutes for any app enabled on groups (`resolve_group_today_app_minutes`), persist/update `GroupAppPolicy` rows, auto-unblock devices when limits are cleared/raised or policies disabled, add `block_group_app()` and `unblock_group_app()`, and include `app_policies` on `GroupResponse`.
  - `backend/app/services/schedule_service.py` — generalize `normalize_schedule_block_mode()` to accept `"internet"` or any registered controllable `app_key`; add `collect_quota_exceeded_app_targets()`, `plan_app_schedule_actions()`, and per-app reconciliation loop (manual group app disable + active app schedule + daily app quota vs. Bonus Timer override + domain/ASN alias sync + `kill_states_for_ip`).
  - `backend/app/services/timer_service.py` — ensure starting a Bonus Timer temporarily clears active app block states for both YouTube and registered controllable apps (Option 4a) and expiring re-enforces policies cleanly before general WAN unblock.
  - `backend/app/services/audit_and_backup_service.py` — serialize/restore `GroupAppPolicy` records on groups while staying backward-compatible with pre-`v1.3.3` backup JSON files.
  - `backend/app/api/groups.py`, `backend/app/api/schedules.py`, `backend/app/api/system.py` — wire `POST /api/v1/groups/{group_id}/apps/{app_key}/block`, `POST /api/v1/groups/{group_id}/apps/{app_key}/unblock`, and `GET /api/v1/system/controllable-apps`.
  - `backend/tests/test_phase20_app_controls.py` *(new)* — end-to-end tests for registry extensibility, group Roblox quota auto-block & rollover/clear auto-unblock, manual inline enable/disable, Roblox-only schedule enforcement, Bonus Timer override precedence, OPNsense alias + `kill_states`, and backup/restore round-trip.
- **Verification Criteria:**
  - `.\backend\.venv\Scripts\ruff.exe check backend` (**0 errors**)
  - `.\backend\.venv\Scripts\mypy.exe backend/app` (**0 issues**)
  - `.\backend\.venv\Scripts\pytest.exe backend/tests --cov=app` (**100% pass rate, `>= 85%` coverage**)

### Step 20.3 — Frontend Group Policies, Inline Toggle Pill, Dynamic Schedules & Analytics (`CP-20.3`)
- **Files to Modify:**
  - `frontend/src/api/client.ts` — add `ControllableAppMeta`, `GroupAppPolicy`, `GroupAppPolicyInput`, widen `ScheduleBlockMode`, add `'roblox'` to `AppUsageKey`, and add API methods (`getControllableApps`, `blockGroupApp`, `unblockGroupApp`).
  - `frontend/src/components/GroupFormModal.tsx` — add extensible **Application Tracking & Daily Limits** section rendering each registered app (`YouTube`, `Roblox`, future apps) with tracking toggle, daily time limit preset/custom minutes, and Enable/Disable switch.
  - `frontend/src/pages/DevicesPage.tsx` — keep YouTube quick-toggle buttons unchanged, add zero global Roblox buttons, and render a compact clickable **App Policy Pill** on group cards that have non-global apps enabled (inline Enable/Disable toggle showing usage/limit/reason).
  - `frontend/src/components/ScheduleFormModal.tsx` & `frontend/src/pages/SchedulesPage.tsx` — replace hardcoded 2-button enforcement scope toggle with a dynamic selector built from controllable apps (`Full Internet`, `YouTube Only`, `Roblox Only`, etc.) and badge display for app-scoped schedules.
  - `frontend/src/pages/AnalyticsPage.tsx` (and drawers as needed) — support `roblox` display metadata/icon color in Application Usage Stats and **Configure Apps** modal.
  - `frontend/src/__tests__/Phase20AppControls.test.tsx` *(new)* — unit tests covering GroupFormModal app policy controls, DevicesPage opt-in pill rendering (confirming absence when disabled and inline toggle when enabled), dynamic ScheduleFormModal scopes, and Roblox analytics card rendering.
- **Verification Criteria:**
  - `npm test` (`vitest run --coverage` — **100% pass rate, `>= 85%` coverage**)
  - `npm run build` (`tsc -b && vite build` — **0 errors**)

### Step 20.4 — Gate 2: Version Bump (`1.3.3`), Container Rebuild & Live Validation (`CP-20.4`)
- Bump version to `1.3.3` in `backend/app/__init__.py`, `backend/pyproject.toml`, and `frontend/package.json`.
- Rebuild & restart container via `docker compose -f docker/docker-compose.yml --env-file .env up -d --build`.
- Verify container is `healthy`, `/api/v1/system/ping` returns `version == "1.3.3"`, and run live read-only smoke checks on `/api/v1/system/controllable-apps`, OPNsense `gateway_roblox_*` aliases, and calibrated Roblox ES telemetry.
- Update `docs/development/FEATURE_BACKLOG.md` status for `FB-P20-001` to `COMPLETED (Phase 20 — v1.3.3)` and create `docs/development/Validation/PHASE20-Verify.md` strictly matching the 3-section layout of `PHASE12-Verify.md`.
- **STOP** and wait for user live UI validation & feedback (including adding the static OPNsense LAN `Reject` rule(s) from `docs/API_KEYS_SETUP.md` Step 1G).

### Step 20.5 — Gate 3: Feedback Log, Exit Report, Merge, Tag `v1.3.3` & Push (`CP-20.5`)
- Process user feedback from `docs/development/Validation/PHASE20-Verify.md`.
- Log any bugs in `docs/development/TEST_AND_BUG_LOG.md` and future requests in `docs/development/FEATURE_BACKLOG.md`.
- Append Phase 20 exit analysis to `docs/development/PHASE_EXIT_REPORTS.md` and update `PLAN.md`.
- Verify `.env`, `AGENTS.md`, and `docs/ES_SCHEMA_DISCOVERY.md` remain untracked/ignored; commit on `v1.3.3`, merge `--no-ff` to `main`, tag `v1.3.3`, and push.
