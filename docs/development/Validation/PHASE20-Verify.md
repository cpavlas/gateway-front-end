# Phase 20 Live UI Validation Report (`PHASE20-Verify.md`)

> **Validation Target:** Single-container Dockerized deployment of `gateway-front-end` running `v1.3.3` at `http://localhost:8080`.  
> **Phase Scope:** Extensible Group Application Controls & Roblox Tracker (`FB-P20-001`) — declarative App Control Registry (`backend/app/core/app_registry.py`), normalized SQLite policy tables (`group_app_policies`, `device_app_states`), least-privilege OPNsense per-app aliases (`gateway_roblox_blocked_devices`, `gateway_roblox_domains`, `gateway_roblox_asns` with `22697`), calibrated Elasticsearch active-gameplay telemetry, opt-in Group card inline Enable/Disable pills (no global Roblox button), dynamic schedule scopes, uniform Bonus Timer precedence, and full YouTube backward compatibility.

---

## 1. Automated Pre-Validation Quality Gate Summary

All automated quality gates have passed with zero failures or regressions prior to live validation:

| Quality Gate | Tooling / Command | Verification Criteria | Status | Results |
| :--- | :--- | :--- | :--- | :--- |
| **Backend Unit & API Suite** | `pytest backend/tests --cov=app` | 100% pass rate, `>= 85%` coverage | **PASSED** | **164 passed, 1 warning in 60.84s** (`86%` coverage across `8,442` stmts) |
| **Backend Lint & Static Analysis** | `ruff check backend` | 0 errors | **PASSED** | `All checks passed!` (0 lint errors) |
| **Backend Static Type Checker** | `mypy backend/app` | 0 type issues | **PASSED** | `Success: no issues found in 35 source files` |
| **Frontend Unit & Component Suite** | `vitest run --coverage` | 100% pass rate, `>= 85%` coverage | **PASSED** | **12 files / 55 passed in 12.94s** (`87.08%` Stmts / `87.88%` Lines) |
| **Frontend TypeScript & Build** | `tsc -b && vite build` | 0 TypeScript or bundle errors | **PASSED** | Built in `250ms` (`2191` modules transformed) |
| **Container Image Rebuild** | `docker compose up -d --build` | Single-container rebuild on `8080` | **PASSED** | Rebuilt `gateway-front-end:latest` (`gateway-frontend-backend-1.3.3`, Gate 2 Fix Pass 2) |
| **Container Healthcheck** | `docker ps` | Container status `Up ... (healthy)` | **PASSED** | `42b2fe95114e` `Up 18 seconds (healthy)` on `0.0.0.0:8080->8000/tcp` |
| **Backend Version Probe** | `GET /api/v1/system/ping` | `version == "1.3.3"` | **PASSED** | `HTTP 200 {"status":"ok","version":"1.3.3"}` |
| **Live Upstream & Schema Diagnostics** | `OPNsense`, `Elasticsearch` & `SQLite` | Live health & `quota_bypassed_date` migration | **PASSED** | OPNsense: `healthy` (`379.6 ms`), ES: `healthy` (`84.48 ms`), `group_app_policies.quota_bypassed_date` present |

---

## 2. What to Verify at `http://localhost:8080`

Log in to `http://localhost:8080` and verify the following functional, OPNsense, and UI deliverables in `v1.3.3`:

### Section A — OPNsense Step 1G Setup & Per-App Alias Provisioning
- [PASS] **Trigger Alias Provisioning:** Enable Roblox tracking on a test Device Group (or toggle Roblox Disable/Enable once) so the backend auto-creates the three aliases on OPNsense via `svc_gateway_ui`'s existing 7 least-privilege permissions.
- [PASS] **Verify Aliases in OPNsense (`Firewall → Aliases`):**
  - `gateway_roblox_blocked_devices` (`Host(s)`) exists.
  - `gateway_roblox_domains` (`Host(s)`) exists and contains Roblox/CDN hostnames (`roblox.com`, `rbxcdn.com`, etc.) with zero `0.0.0.0` sinkhole entries.
  - `gateway_roblox_asns` (`BGP ASN`) exists and contains `22697`.
- [PASS] **Add Static LAN `Reject` Rule(s) (`docs/API_KEYS_SETUP.md` Step 1G):**
  - Rule 1: `Reject`, `LAN` `in`, `any` proto, Source `gateway_roblox_blocked_devices` → Destination `gateway_roblox_domains` (Invert unchecked, Log checked).
  - Rule 2: `Reject`, `LAN` `in`, `any` proto, Source `gateway_roblox_blocked_devices` → Destination `gateway_roblox_asns` (Invert unchecked, Log checked).
  - Place both rules above your default `LAN net -> any` allow rule and click **Apply Changes**.

### Section B — Group Profile Roblox Tracking & Inline Enable/Disable Pill (`Devices` Tab)
- [PASS] **Zero Global Roblox Buttons:** Confirm there is **no** global Roblox quick-toggle button on individual device rows or on unconfigured group card toolbars.
- [PASS] **Extensible Group Modal Section:** Open **New Group / Profile** or **Edit Profile** (`GroupFormModal`) and confirm the new **Application Tracking & Daily Limits** section appears beneath the existing YouTube quota box, showing **Enable Roblox Tracking & Limits**.
- [PASS] **Configure Roblox on a Group:** Check **Enable Roblox Tracking & Limits**, set a daily time limit preset (e.g., `1h / day (60m)`) or custom minutes, and save.
- [PASS] **Opt-In Group Card Pill & Inline Toggle (Re-Verify `BUG-P20-002`):**
  - Confirm **only** the group with Roblox enabled displays the compact pill (`Roblox: Xm / 60m`) with the button always reflecting the **opposite** of current effective state (`Disable` when allowed, `Enable` when blocked).
  - After quota is reached (`Quota Reached` + **`Enable`**), click **`Enable`**: confirm OPNsense removes device IP(s), the pill switches to emerald **`Override`** with **`Disable`**, and Roblox stays allowed for the rest of today until midnight.
  - While quota is reached and a **`+20m` Bonus Timer** is active, confirm the pill displays emerald **`Bonus`** with **`Disable`**. Click **`Disable`** to verify Roblox is selectively disabled (`Disabled` + **`Enable`**) while YouTube remains on Bonus Time.
  - Click **`Enable`** after manual disable to restore access cleanly.

### Section C — Roblox Daily Time Quota & Bonus Timer Precedence
- [PASS] **Quota Auto-Block:** On a group with active Roblox usage today, temporarily set the daily Roblox limit below today's displayed minutes (e.g., `15m`) and wait up to 60s (or click **Reconcile Policies** on the `Schedules` tab). Confirm the group pill shows **`Quota Reached`** and device IP(s) are added to `gateway_roblox_blocked_devices`.
- [PASS] **Bonus Timer Override (Option 4a):** Start a **`+20m` Bonus Timer** on that group and confirm both Roblox and YouTube blocks are temporarily lifted immediately.
- [PASS] **Timer Processing Modal & Raise / Clear Quota Auto-Unblock (Re-Verify `FB-P20-002`):**
  - Start or cancel a timer (clicking the **`x`** on an active Bonus/Pause button) and confirm a centered **`Updating Timer & Firewall Policies`** modal with spinner appears until OPNsense sync and query refresh finish.
  - Raise or clear the Roblox daily limit above today's usage in **Edit Profile**, save, and confirm Roblox access is automatically restored.

### Section D — Dynamic `Roblox Only` Recurring Schedules (`Schedules` Tab)
- [PASS] **Dynamic Scope Picker:** Click **New Schedule Rule** and confirm **Schedule Enforcement Mode** displays **`Full Internet Block`**, **`YouTube Only`**, and **`Roblox Only`**.
- [PASS] **Create & Inspect Schedule:** Create a test **`Roblox Only`** schedule, verify the sky-blue **`Roblox Only`** badge on the schedule card and inside the **7-Day Weekly Timeline** tooltip, and confirm snoozing/disabling/deleting the rule cleanly restores Roblox access.

### Section E — Analytics Roblox Telemetry & YouTube Regression Check
- [PASS] **Roblox Telemetry Card (Opt-In):** On **`Analytics` → `Application Usage Stats` → `Configure Apps`** (or **`System` → `Application Telemetry Visibility`**), enable **`Roblox`**, save, and confirm the **Roblox** card appears with calibrated active minutes, event count, DNS queries, bytes, and top devices (click to open detail modal).
- [PASS] **YouTube Unchanged:** Confirm existing YouTube quick-toggle buttons on device rows and group cards, YouTube daily quota pill, and `YouTube Only` schedules continue working identically with zero regressions.
- [PASS] **Header Version:** Confirm the top header displays **`v1.3.3`** and **`HEALTHY`**.

---

## 3. User Validation Feedback

Please record your verification observations, feedback, and notes below:

```markdown
### Verification Results:
- [PASS] Section A: OPNsense Step 1G Setup & Per-App Alias Provisioning: (PASS / NOTES)
- [PASS] Section B: Group Profile Roblox Tracking & Inline Enable/Disable Pill: (PASS — verified after Gate 2 Fix Pass 2 for `BUG-P20-003`)
- [PASS] Section C: Roblox Daily Time Quota & Bonus Timer Precedence: (PASS — verified after Gate 2 Fix Pass 2 for `BUG-P20-003`)
- [PASS] Section D: Dynamic Roblox Only Recurring Schedules: (PASS / NOTES)
- [PASS] Section E: Analytics Roblox Telemetry & YouTube Regression Check: (PASS / NOTES)

### User Observations / Feature Requests:
- *(Gate 2 Fix Pass 2 verified for `BUG-P20-003`.)*
- Final sign-off: validation complete, everything appears to be working as planned now.
```
