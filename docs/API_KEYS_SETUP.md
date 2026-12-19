# API Key Generation, Firewall Rule & Least-Privilege Scoping Guide

This guide walks through setting up the required firewall aliases, LAN enforcement rules (for both full-internet blocking and selective YouTube blocking), service accounts, and least-privilege API keys for:
1. **OPNsense** *(developed and validated for `OPNsense 26.7.7-amd64`)*
2. **Elasticsearch** *(developed and validated for `Elasticsearch 9.4.3` & Elastic `pfSense` Integration `1.25.4` / `logs-pfsense.log*`)*

All generated secrets belong exclusively in the root `.env` file (which is ignored by Git and excluded from Docker build layers).

---

## 1. OPNsense Setup (`OPNsense 26.7.7-amd64`)

### Step 1A: Create the `gateway_blocked_devices` Firewall Alias (Full Internet Block)
1. Log into your OPNsense web interface.
2. Navigate to **Firewall → Aliases** and click **+** (Add).
3. Configure the alias:
   - **Enabled:** Checked
   - **Name:** `gateway_blocked_devices` *(must match `OPNSENSE_BLOCK_ALIAS` in `.env`)*
   - **Type:** `Host(s)`
   - **Content:** Leave empty initially
   - **Description:** `Managed by Gateway Front-End Container`
4. Click **Save**, then click **Apply** at the bottom of the Aliases page so the underlying `pf` table is initialized.

### Step 1B: Create the LAN Firewall Rule for Blocked Devices (Full Internet Block)
1. *(If you don't already have a Private Networks alias)* In **Firewall → Aliases**, create an alias named `RFC1918_Private_Networks` of type `Network(s)` containing `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`.
2. Navigate to **Firewall → Rules → LAN** (and any other client VLANs you want controlled) and click **+** (Add):
   - **Action:** `Reject` *(recommended over `Block` so browsers/apps fail immediately instead of hanging)*
   - **Interface:** `LAN`
   - **Direction:** `in`
   - **TCP/IP Version:** `IPv4+IPv6` (or `IPv4`)
   - **Protocol:** `any`
   - **Source:** `gateway_blocked_devices`
   - **Destination / Invert:** Checked (**Invert**)
   - **Destination:** `RFC1918_Private_Networks`
   - **Description:** `Reject WAN/Internet traffic for devices in gateway_blocked_devices`
3. Place this rule **near the top of your LAN rule list** (above your default `LAN net -> any` allow rule, and below any anti-lockout or local DHCP/DNS rules).
4. Click **Save** and **Apply Changes**.

---

### Step 1C: Create the Least-Privilege API Group & Service User (`OPNsense 26.7.7-amd64`)
Never use the `root` API key. Instead, create a dedicated non-login service user restricted to the exact MVC controllers needed by this application:

1. **Create Group (`System → Access → Groups`):**
   - Click **+** (Add), set **Group name** to `gateway_controller`, and click **Save**.
   - Click the **Edit (pencil)** icon on `gateway_controller`, then click **Edit** next to **Assigned Privileges** (or select directly in the **Assigned Privileges** multi-select modal).
   - In **OPNsense 26.7.7-amd64**, search for and check **only** these 7 privileges:
     1. **`Firewall: Aliases`** *(filter by `Aliases` — internal key `page-firewall-aliases`; unlocks read-only `api/firewall/alias/get*`, `list*`, `search*`, `export`)*
     2. **`Firewall: Alias: Edit`** *(filter by `Alias: Edit` — internal key `page-firewall-alias-edit`; unlocks `api/firewall/alias/*` including `add_item`, `set_item`, and `reconfigure`)*
     3. **`Diagnostics: PF Table IP addresses`** *(filter by `PF Table` — internal key `page-diagnostics-tables`; unlocks runtime `api/firewall/alias_util/*` for instant `list`, `add`, and `delete`)*
     4. **`Diagnostics: ARP Table`** *(filter by `ARP` — internal key `page-diagnostics-arptable`; unlocks snake_case `api/diagnostics/interface/get_arp*` and `api/diagnostics/interface/search_arp*`)*
     5. **`Diagnostics: Show States`** *(filter by `States` — internal key `page-diagnostics-showstates`; unlocks `api/diagnostics/firewall/query_states*` and `api/diagnostics/firewall/kill_states*`)*
     6. **`Services: Dnsmasq DNS/DHCP: Settings`** *(filter by `Dnsmasq` — internal key `page-services-dnsmasq`; unlocks `api/dnsmasq/*` including `/api/dnsmasq/leases/search`. Note: in OPNsense 26.7.7-amd64 there is no separate `Leases` privilege, and `Services: Dnsmasq DNS/DHCP: Logfile` is **not** needed)*
     7. **`Firewall: NAT: Port Forward`** *(filter by `Port Forward` or `d_nat` — internal key `page-firewall-nat-portforward`; unlocks read-only `api/firewall/d_nat/searchRule` so the `Firewall` tab can inspect configured Destination NAT port-forward mappings even when a forwarded port has had zero recent traffic)*
   - Click **Save** twice. *(Ensure `GUI - All pages` is **NOT** checked.)*

2. **Create User (`System → Access → Users`):**
   - Click **+** (Add) to open the **Edit User** modal dialog.
   - **Username:** `svc_gateway_ui`
   - **Scrambled Password:** Check the box (*"Generate a scrambled password to prevent local database logins for this user."*).
   - **Login shell:** Leave set to **`Default (none for all but root)`** *(OPNsense automatically disables shell access / maps this to `/sbin/nologin` for all non-root accounts)*.
   - **Group membership:** Select `gateway_controller`.
   - Click **Save** at the bottom-right of the modal.

3. **Generate API Key & Secret (`System → Access → Users` Grid):**
   - In `OPNsense 26.7.7-amd64`, API keys are generated from the main **Users** table (outside the `Edit User` modal):
     - Locate the `svc_gateway_ui` row in the **Users** table and click the **ticket (`+` API key) icon** in the right-hand commands column *(or switch to the **API Keys** tab at the top of the Users page and click **+** for `svc_gateway_ui`)*.
   - A text file (`*_svc_gateway_ui_apikey.txt`) downloads automatically containing:
     ```ini
     key=YOUR_OPNSENSE_KEY
     secret=YOUR_OPNSENSE_SECRET
     ```
   - Copy `key` into `OPNSENSE_API_KEY` and `secret` into `OPNSENSE_API_SECRET` in `.env`, then delete the downloaded `.txt` file.

> **OPNsense 26.7.7-amd64 Endpoint Note:** Beginning in OPNsense 25.7/26.x, MVC ACL patterns enforce `snake_case` endpoint paths for non-root API keys (for example, `/api/diagnostics/interface/get_arp` or `/api/diagnostics/interface/search_arp` instead of legacy camelCase `getArp`). The backend `OPNsenseClient` uses these 26.7 `snake_case` endpoints natively.

---

### Step 1D: Enable Selective YouTube Blocking on OPNsense (Keep Plex & General Internet Allowed)

The application supports per-device and per-group **YT Allowed / YT Blocked** controls so you can block **YouTube** on specific devices or groups while keeping **Plex** (`plex.tv`, `plex.direct`, `:32400`) and all other websites/Google services working normally.

#### 1. Verify (or Create) the Two YouTube Aliases (`Firewall → Aliases`)
Using the `Firewall: Alias: Edit` privilege configured in Step 1C, the backend **automatically provisions and updates** both aliases on OPNsense whenever you toggle **YT Blocked / YT Allowed**:

| Alias Name (Default `.env`) | Type | Purpose & Managed Content |
| :--- | :---: | :--- |
| **`gateway_youtube_blocked_devices`**<br/>*(`OPNSENSE_YOUTUBE_BLOCK_ALIAS`)* | `Host(s)` | Dynamically holds the IPv4 addresses of LAN devices that currently have **YouTube Blocked** (`YT Blocked`). |
| **`gateway_youtube_domains`**<br/>*(`OPNSENSE_YOUTUBE_DOMAINS_ALIAS`)* | `Host(s)` | Holds YouTube & Google Video FQDNs resolved by OPNsense's `filterdns` daemon into `pf` table IPs:<br/>`youtube.com`, `www.youtube.com`, `m.youtube.com`, `music.youtube.com`, `kids.youtube.com`, `youtu.be`, `googlevideo.com`, `ytimg.com`, `i.ytimg.com`, `s.ytimg.com`, `yt3.ggpht.com`, `youtubei.googleapis.com`, `youtube-nocookie.com`. |

- **To verify in OPNsense:** Navigate to **Firewall → Aliases** and confirm that both `gateway_youtube_blocked_devices` and `gateway_youtube_domains` appear in the list and have **Enabled** checked. *(If you want to add any custom regional YouTube CDN hostnames later, you can append them directly to `gateway_youtube_domains` in the OPNsense GUI.)*

#### 2. Create the LAN Firewall Rule for Selective YouTube Blocking (`Firewall → Rules → LAN`)
For OPNsense to drop traffic matching those two aliases, add a single **Reject** rule on your LAN interface:

1. Navigate to **Firewall → Rules → LAN** (and any other client VLANs you want controlled) and click **+** (Add).
2. Configure the rule with the following settings:
   - **Action:** `Reject` *(recommended over `Block` so the YouTube mobile/TV app or browser fails immediately instead of spinning)*
   - **Disabled:** Unchecked (Enabled)
   - **Interface:** `LAN`
   - **Direction:** `in`
   - **TCP/IP Version:** `IPv4` (or `IPv4+IPv6`)
   - **Protocol:** `any` *(important: covers both TCP `80/443` and UDP `443` / HTTP/3 QUIC used by YouTube apps on iOS, Android, and Apple TV)*
   - **Source / Invert:** Unchecked
   - **Source:** `gateway_youtube_blocked_devices`
   - **Destination / Invert:** **Unchecked** *(unlike the full-internet rule, do **NOT** invert destination — we only want to reject traffic destined for `gateway_youtube_domains`)*
   - **Destination:** `gateway_youtube_domains`
   - **Log:** Checked *(recommended so rejected YouTube packets appear in Elasticsearch `logs-pfsense.log*` analytics)*
   - **Description:** `Reject YouTube traffic for devices in gateway_youtube_blocked_devices (Plex & general internet allowed)`
3. **Rule Ordering (`Firewall → Rules → LAN`):**
   - Place this rule **near the top of your LAN rule list**, right above or below your `gateway_blocked_devices` rule and **above** your general `LAN net -> any` allow rule:
     1. Anti-Lockout / Local Gateway DNS & DHCP rules
     2. **`Reject` — Source: `gateway_blocked_devices` → Destination: `!RFC1918_Private_Networks`** *(Full Internet Block)*
     3. **`Reject` — Source: `gateway_youtube_blocked_devices` → Destination: `gateway_youtube_domains`** *(Selective YouTube Block)*
     4. Default `Allow` — Source: `LAN net` → Destination: `any` *(Allows Plex & all other internet traffic)*
4. Click **Save**, then click **Apply Changes**.

#### 3. Recommended OPNsense DNS & Client Cache Considerations
- **Ensure LAN Clients Use OPNsense Unbound DNS:**
  - OPNsense's `filterdns` daemon resolves the hostnames in `gateway_youtube_domains` through OPNsense's local DNS resolver (`Unbound`) and populates the `gateway_youtube_domains` PF table with the returned A/AAAA records. Having LAN clients use your OPNsense gateway for DNS ensures clients resolve the exact same Google/YouTube edge IPs that `filterdns` loads into PF.
- **Immediate State Termination (`kill_states`):**
  - Whenever you click **`YT Blocked`** on a device or group in the Gateway UI, the backend adds the device IP(s) to `gateway_youtube_blocked_devices` and immediately invokes `/api/diagnostics/firewall/kill_states` for that device IP so existing open TCP/QUIC streams are severed without waiting for connection timeouts.

---

### Step 1E: Custom Domain & BGP ASN Blocking Aliases (`v1.3.0` Analytics Blocking)

When you use **Block Domain** or **Block ASN** from the **Analytics** tab or **Device Analytics Drawer**, the backend automatically creates and updates three OPNsense Firewall Aliases via `Firewall: Alias: Edit`:

| Alias Name | Type | Managed Content |
| :--- | :---: | :--- |
| **`gateway_custom_blocked_domains`** | `Host(s)` | Blocked FQDNs (resolved dynamically by OPNsense `filterdns`). |
| **`gateway_custom_blocked_asns`** | `BGP ASN` | Numeric BGP ASNs (e.g., `32934`) for blocked destination organizations. |
| **`gateway_custom_blocked_devices`** | `Host(s)` | LAN IPv4 addresses of devices scoped to custom per-device rules *(empty when only global rules are active, or use separate global vs. device-scoped rules)*. |

To enforce these aliases on OPNsense (**Firewall → Rules → LAN**, placed above your default `LAN net -> any` allow rule):
- Add a **`Reject`** rule (`Interface: LAN`, `Direction: in`, `Protocol: any`) for **Source:** `LAN net` (or `gateway_custom_blocked_devices` if scoping to selected devices) → **Destination:** `gateway_custom_blocked_domains`.
- Add a matching **`Reject`** rule for **Destination:** `gateway_custom_blocked_asns` *(ensure OPNsense IP/ASN lists are enabled under `Firewall → Aliases` / BGP ASN tables)*.
- Click **Save** and **Apply Changes**.

---

### Step 1F: External WAN IP Blocklist Alias (`gateway_wan_blocked_ips`)

On backend startup (and whenever you block a public IP via **Top Blocked External WAN Scanners**, **Open Port Sessions Drawer**, or the **Blocked External WAN IPs** card on the **Firewall** tab), the portal automatically provisions and persists `gateway_wan_blocked_ips` (`OPNSENSE_WAN_BLOCK_ALIAS`, type `Host(s)`).

To drop unsolicited inbound WAN traffic from any IP added to this blocklist:
1. Navigate to **Firewall → Rules → WAN** and click **+** (Add).
2. Configure the rule:
   - **Action:** `Block` (or `Drop`)
   - **Interface:** `WAN`
   - **Direction:** `in`
   - **TCP/IP Version:** `IPv4`
   - **Protocol:** `any`
   - **Source:** `gateway_wan_blocked_ips`
   - **Destination:** `any`
   - **Log:** Checked *(recommended so dropped scanner probes appear in Elasticsearch telemetry)*
   - **Description:** `Block external WAN IPs managed in gateway_wan_blocked_ips`
3. Place this rule near the **top of your WAN rule list** (above any `NAT` port-forward allow rules), click **Save**, and click **Apply Changes**.

---

### Step 1G: Enable Selective Roblox Blocking on OPNsense (`v1.3.3` Extensible App Controls)

Using the existing 7 least-privilege permissions assigned to `svc_gateway_ui` (no `Firewall: Rules: Edit` privilege required), the backend automatically creates and maintains three OPNsense aliases when a Device Group enables Roblox tracking/blocking or a Roblox-only schedule is created:

| Alias Name | Type | Managed Content |
| :--- | :---: | :--- |
| **`gateway_roblox_blocked_devices`** | `Host(s)` | LAN IPv4 addresses of devices currently blocked from Roblox (by group quota, manual disable, or Roblox-only schedule). |
| **`gateway_roblox_domains`** | `Host(s)` | Roblox & CDN hostnames (`roblox.com`, `rbxcdn.com`, `rbxinfra.com`, `rbxinfra.net`, `robloxlabs.com` + ES-harvested subdomains). |
| **`gateway_roblox_asns`** | `BGP ASN` | Roblox autonomous system number (`22697`) covering direct UDP/TCP game server connections (`3478`, `443`, `49152–65535`). |

To enforce Roblox blocking on OPNsense (**Firewall → Rules → LAN**, placed above your default `LAN net -> any` allow rule and alongside the YouTube rule):
1. **Rule 1 — Reject Roblox Domains:**
   - **Action:** `Reject`, **Interface:** `LAN`, **Direction:** `in`, **Protocol:** `any`
   - **Source:** `gateway_roblox_blocked_devices`
   - **Destination:** `gateway_roblox_domains` *(Invert unchecked)*
   - **Log:** Checked
   - **Description:** `Reject Roblox domain traffic for devices in gateway_roblox_blocked_devices`
2. **Rule 2 — Reject Roblox Game Servers (ASN `22697`):**
   - **Action:** `Reject`, **Interface:** `LAN`, **Direction:** `in`, **Protocol:** `any`
   - **Source:** `gateway_roblox_blocked_devices`
   - **Destination:** `gateway_roblox_asns` *(Invert unchecked)*
   - **Log:** Checked
   - **Description:** `Reject direct Roblox game server traffic (AS22697) for devices in gateway_roblox_blocked_devices`
3. Click **Save**, then click **Apply Changes**.

> **Immediate State Termination:** When Roblox is disabled for a group (quota hit, manual toggle, or schedule start), the backend adds device IP(s) to `gateway_roblox_blocked_devices` and immediately invokes `/api/diagnostics/firewall/kill_states` so active UDP/TCP game sessions are severed immediately.

---

## 2. Elasticsearch Setup (`Elasticsearch 9.4.3`)

When OPNsense firewall (`filterlog`) and DNS (`unbound`) logs are ingested via the **Elastic `pfSense` Integration (`v1.25.4`)** into the **`logs-pfsense.log*`** data stream (`logs-pfsense.log-default`), scope your read-only API key directly to `logs-pfsense.log*`.

### Step 2A — Create the Scoped Read-Only API Key for `logs-pfsense.log*`
In **Kibana (`v9.4.3`) → Management → Dev Tools → Console** (or via **Stack Management → Security → API Keys**), run:

```json
POST /_security/api_key
{
  "name": "gateway-frontend-pfsense-logs-readonly",
  "role_descriptors": {
    "gateway_pfsense_logs_readonly": {
      "cluster": [ "monitor" ],
      "indices": [
        {
          "names": [ "logs-pfsense.log*" ],
          "privileges": [ "read", "view_index_metadata" ]
        }
      ]
    }
  }
}
```

- **Why `"cluster": ["monitor"]`?** Allows `/api/v1/system/health` (`client.info()`, `client.ping()`, and `GET /_cluster/health`) to verify cluster reachability, report overall **Cluster Health** (`GREEN`, `YELLOW`, `RED`), and report **Shard Counts** (`Assigned`, `Unassigned`, `Relocating`) on the System Connectivity tab without granting any write or administrative permissions.
- **Why `"names": ["logs-pfsense.log*"]`?** Restricts document searches (`read`) and field mapping checks (`view_index_metadata`) strictly to the `logs-pfsense.log` data stream and its backing `.ds-logs-pfsense.log-*` indices.
- Copy the **`encoded`** value from the JSON response (Base64-encoded `id:api_key`) and set it in `.env`:
  ```dotenv
  ELASTICSEARCH_API_KEY=PASTE_ENCODED_STRING_HERE
  ELASTICSEARCH_INDEX_PATTERNS=logs-pfsense.log*
  ```

> **Multi-Node High Availability (`v1.3.0`):** `ELASTICSEARCH_URL` supports comma-separated cluster node URLs (e.g., `https://es01.example.local:9200, https://es02.example.local:9200, https://es03.example.local:9200`) configured either in `.env` or live inside **System → Integration Settings**. Optional self-signed cluster CA certificates can be supplied via `ELASTICSEARCH_CA_CERT_PATH`.

---

## 3. Plex Media Server Setup (Optional Playback Telemetry)

Connecting your **Plex Media Server** enables real-time **Now Playing** session cards (user, show/episode title, player/platform, resolution, transcode bitrate, playback `%`) and accurate L2 Smart TV active-minutes correlation inside **Application Usage Stats**.

1. Retrieve your `X-Plex-Token` from an authenticated Plex Web session (see Plex support documentation: inspect any media item's XML info and copy `X-Plex-Token=...` from the URL).
2. Set `PLEX_BASE_URL` and `PLEX_API_TOKEN` in `.env` (or configure them directly in the UI under **System → Integration Settings** — comma-separated URLs are supported for failover):
   ```dotenv
   PLEX_BASE_URL=https://plex.example.local:32400
   PLEX_API_TOKEN=PASTE_YOUR_X_PLEX_TOKEN_HERE
   PLEX_VERIFY_SSL=false
   PLEX_TIMEOUT_SECONDS=8
   ```
3. Run **Test All Connections** from the **System** tab to verify Plex reachability alongside OPNsense, Elasticsearch, and SQLite.
