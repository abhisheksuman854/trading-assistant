# Phase 3E.5.2.8.2H: Home Mac VPN Integration Diff & Remote Authorization Review Report

**Phase:** Phase 3E.5.2.8.2H  
**Date:** 15 November 2026  
**Role:** Senior macOS Infrastructure Engineer, Application Security Auditor & Systems Architect  
**Machine:** Home Mac ONLY (`abhisheks-MacBook-Pro.local`)  
**Repository:** `/Users/abhisheksuman/Documents/GitHub/trading-assistant`  
**Branch:** `main` (`HEAD`: `0c831a304801f3f440ba0389f56de6500186d897`)  
**Mode:** Architectural Diff Audit, Security Gate Verification & Authorization Review  
**Final Verdict:** `VPN_INTEGRATION_AND_REMOTE_AUTHORIZATION_VERIFIED`

---

## 1. Executive Summary

This phase conducts an exhaustive architectural review of the Home Mac runtime changes introduced in Phase 3E.5.2.8.2G and audits all remote access authorization gates before any Tailscale access policy or network grant is considered.

Following the enrollment of the Office Mac (`abhisheks-macbook-air`, `100.95.157.49`) in Phase 3E.5.2.8.3 under a strict default-deny Tailscale policy (`grants: []`, `ssh: []`), this review establishes five fundamental security and architectural invariants:
1. **VPN Detection is Strictly Informational & Decoupled from Authorization:** The Tailscale probe in `RuntimeHealthCoordinator` verifies local daemon and interface presence (`BackendState == "Running"`, IP in `100.64.0.0/10` / `fd7a:115c:a1e0::/48`, and kernel socket bind corroboration). Setting `vpn_connected: true` does **not** grant or imply remote access.
2. **Mandatory Device & Application Authentication:** Even if Tailscale network packets from `100.95.157.49` reach the Home Mac, raw network delivery does **not** grant application access. Every incoming remote HTTP request requires an asymmetric ECDSA P-256 challenge-response authenticated bearer token. Missing or invalid credentials result in HTTP `401 AUTH_REQUIRED`.
3. **Narrow Route Allowlist & Total Exclusion of `/api/ledger`:** `GET /api/ledger` is strictly excluded from `ALLOWED_REMOTE_ROUTE_METHODS`. Remote requests to read the ledger fail closed with HTTP `403 ENDPOINT_NOT_AUTHORIZED_FOR_REMOTE`. The Office Mac can never access personal financial journal data or account balances.
4. **Remote Inaccessibility of Mutation & Owner Endpoints:** All state-changing routes (`/api/runtime/shutdown`, `/api/broker/authenticate`, `/api/remote/devices/*`, `/api/ledger/*`) are guarded by `HOME_OWNER_ONLY_ENDPOINTS` and unconditionally rejected with HTTP `403 HOME_OWNER_ONLY_OPERATION` from any non-loopback IP. Order execution remains permanently disabled across all endpoints.
5. **TLS and All 6 Gates Enforced Before Remote Availability:** `remote_available` is forced to `False` unless all six mandatory gates are simultaneously satisfied: `remote_mode_enabled`, `tls_enabled`, `owner_initialized`, `backend_healthy`, `not owner_shutdown_requested`, and `vpn_connected`.

---

## 2. Peer Network Context & Topology Baseline

The private Tailscale mesh identities across both nodes are established and recorded:

| Parameter | Home Mac (Host / Server) | Office Mac (Client / Workstation) |
| :--- | :--- | :--- |
| **Device Hostname** | `abhisheks-MacBook-Pro.local` | `Abhisheks-MacBook-Air.local` |
| **Tailnet MagicDNS FQDN** | `abhisheks-macbook-pro.tailc9c809.ts.net` | `abhisheks-macbook-air.tailc9c809.ts.net` |
| **Assigned Tailscale IPv4** | `100.94.158.50` | `100.95.157.49` |
| **Assigned Tailscale IPv6** | `fd7a:115c:a1e0::2601:9fee` | `fd7a:115c:a1e0::ea2c:9d32` |
| **Tailscale Subnet / Interface** | `utun4` (`100.64.0.0/10`) | `utun4` (`100.64.0.0/10`) |
| **Current Network Grant State** | **Blocked by default** (`grants: []`) | **Blocked by default** (`grants: []`) |
| **Tailscale SSH / Serve / Funnel** | **Disabled** (`RunSSH: false`, no serve) | **Disabled** (`RunSSH: false`, no serve) |

---

## 3. Detailed Review of Areas

### 3.1 Area 1: VPN Detection Diff & Decoupling from Authorization

#### Source Diff Analysis (`backend/app/runtime/health_and_safety.py`)
Phase 3E.5.2.8.2G introduced three key components:
1. `find_tailscale_bin()`: Searches standard macOS locations (`PATH`, `/opt/homebrew/bin`, `/usr/local/bin`, and `Tailscale.app/Contents/MacOS`).
2. `is_ip_bound_to_local_interface(ip)`: Corroborates that the assigned IP is actively registered in the OS kernel by executing a local non-transmitting datagram bind (`socket.socket(..., SOCK_DGRAM).bind((ip, 0))`). If the IP is absent from local OS interfaces, the kernel raises `EADDRNOTAVAIL` and the probe fails closed.
3. `probe_vpn_status()`: Executes `tailscale status --json`, checks `BackendState == "Running"`, validates that `Self.TailscaleIPs` contains addresses in `100.64.0.0/10` or `fd7a:115c:a1e0::/48`, and corroborates with `is_ip_bound_to_local_interface()`.
4. `check_vpn_status()`: Throttles execution via a 10-second TTL cache (`self.vpn_probe_ttl_seconds = 10.0`), preventing repeated subprocess calls during high-frequency `/api/health` polling.

#### Authorization Decoupling Invariant
- **Observation:** `vpn_connected` is a passive status boolean populated under `signals.remote_client_connectivity.vpn_connected`.
- **Enforcement:** `vpn_connected: true` does **not**:
  - Authorize any HTTP route.
  - Bypass authentication or create sessions.
  - Expose credentials or secret keys.
  - Bind ports or alter firewall rules.
- **Local vs Remote Classification:**
  - In local-only mode (`remote_mode_enabled == False`), `VPN_DISCONNECTED` is **never** appended to `failure_reasons`. Local engine health is never degraded by an offline VPN.
  - In remote mode (`remote_mode_enabled == True`), a failed VPN check sets `vpn_connected: false`, appends `VPN_DISCONNECTED` to `failure_reasons`, and forces `remote_available = False`.

---

### 3.2 Area 2: Device & Application Authentication for Incoming Office Mac Requests

#### Multi-Layer Defense Architecture
Raw network reachability via Tailscale is strictly separated from application-layer authorization:

```
[Office Mac: 100.95.157.49]
       │
       │  (1) Tailscale WireGuard Transport (Network Layer)
       ▼
[Home Mac: 100.94.158.50:8000]
       │
       │  (2) HTTP Handler: ApiHandler._authorize() [backend/app/main.py:534]
       │       - Inspect client_ip: "100.95.157.49"
       │       - Reject forged headers: X-Forwarded-For, Forwarded, Tailscale-User-Login -> 403 FORGED_PROXY_HEADERS
       │       - Reject URL query tokens: ?token=, ?access_token= -> 400 URL_TOKEN_FORBIDDEN
       │       - Verify Host header matches bind host / MagicDNS
       ▼
[RemoteAccessManager.authorize_request()] [backend/app/runtime/security.py:2460]
       │
       ├─► (3) Route Allowlist Gate:
       │         is_endpoint_allowed_for_remote(path, method)
       │         -> Rejects /api/ledger, /api/runtime/shutdown, etc. -> 403 ENDPOINT_NOT_AUTHORIZED_FOR_REMOTE
       │
       ├─► (4) Token Presence Gate:
       │         Extract "Authorization: Bearer <token>"
       │         -> Missing header -> 401 AUTH_REQUIRED
       │
       ├─► (5) Session Validity & IP Binding Gate:
       │         Lookup session in self.sessions
       │         -> Expired session -> 401 SESSION_EXPIRED
       │         -> Session bound to IP != "100.95.157.49" -> 403 SESSION_IP_MISMATCH
       │
       └─► (6) Device Status Gate:
                 Lookup device in self.devices
                 -> Status != ACTIVE -> 403 DEVICE_NOT_APPROVED / DEVICE_REVOKED
```

#### Cryptographic Asymmetric Authentication Handshake
Office Mac remote sessions cannot be established via static passwords:
1. **Challenge Request (`POST /api/remote/challenge`):** Office Mac requests a single-use random 32-byte cryptographic nonce, valid for 60 seconds and tied to `client_ip="100.95.157.49"`.
2. **Keychain Asymmetric Signature:** Office Mac signs the challenge nonce using its ECDSA P-256 private key stored in the macOS Keychain (`service: "tradelens.device.office-mac-air"`). The private key never leaves the Office Mac.
3. **Signature Verification (`POST /api/remote/auth`):** Home Mac verifies the signature against the pre-approved public key fingerprint (`d4a1e9...`) stored in `remote_auth.json`.
4. **Short-Lived Bearer Token:** Upon successful verification, Home Mac issues an ephemeral bearer token (default 300s TTL) strictly bound to `100.95.157.49`.

---

### 3.3 Area 3: Remote Route Allowlist & Total Exclusion of `/api/ledger`

#### Strict Remote Route Allowlist
In `backend/app/runtime/security.py` (lines 57–70):
```python
ALLOWED_REMOTE_ROUTE_METHODS: Dict[str, Set[str]] = {
    "/api/health": {"GET"},
    "/api/scan": {"GET"},
    "/api/indices": {"GET"},
    "/api/positions/monitor": {"POST"},
    "/api/verify-tip": {"POST"},
    "/api/universe": {"GET"},
    "/api/remote/heartbeat": {"POST"},
    "/api/remote/logout": {"POST"},
    "/api/setup/state": {"GET"},
}
```

#### Verification of Ledger Exclusion
- **Removal Audit:** `"/api/ledger": {"GET"}` was completely removed from `ALLOWED_REMOTE_ROUTE_METHODS` in Phase 3E.5.2.8.2D.
- **Fail-Closed Behavior:**
  - Any request from a non-loopback IP (e.g. `100.95.157.49`) to `GET /api/ledger` returns:
    ```json
    {
      "error": "Endpoint '/api/ledger' (GET) is not authorized for remote sessions.",
      "reason_code": "ENDPOINT_NOT_AUTHORIZED_FOR_REMOTE",
      "remote_available": false,
      "storage_policy": "MEMORY_ONLY"
    }
    ```
    with HTTP status `403 Forbidden`.
  - This check executes before any handler logic or filesystem access. Even an authenticated Office Mac session with a valid token is strictly blocked from reading `/api/ledger`.
- **Local Loopback Preserved:** The Home Mac local dashboard (`client_ip == "127.0.0.1"`) is authorized as `LOOPBACK_LOCAL_AUTHORIZED` (HTTP 200) without requiring credentials.

---

### 3.4 Area 4: Remote Inaccessibility of Mutation & Owner Endpoints

#### Owner-Only Endpoint Definition
In `backend/app/runtime/security.py` (lines 80–93):
```python
HOME_OWNER_ONLY_ENDPOINTS: Set[str] = {
    "/api/runtime/shutdown",
    "/api/broker/authenticate",
    "/api/remote/devices",
    "/api/remote/devices/register",
    "/api/remote/devices/approve",
    "/api/remote/devices/revoke",
    "/api/remote/devices/remove",
    "/api/ledger/trade",
    "/api/ledger/trade/delete",
    "/api/ledger/clear",
    "/api/ledger/import-chat",
    "/api/ledger/settings",
}
```

#### Enforcement Rules
1. **Physical Loopback Restriction:**
   Any request targeting a path in `HOME_OWNER_ONLY_ENDPOINTS` originating from a non-loopback IP (`client_ip != "127.0.0.1"`) is immediately rejected with:
   - HTTP Status: `403 Forbidden`
   - Reason Code: `"HOME_OWNER_ONLY_OPERATION"`
   - Even if the remote request supplies the correct Home Mac owner password, it is rejected before credential evaluation.
2. **Permanent Order Execution Disablement:**
   - All order placement routes (`/api/order*`, `/api/orders/*`, `/api/trade/*`) are rejected with HTTP 403 `ORDER_EXECUTION_STRICTLY_DISABLED` or HTTP 404.
   - `order_execution_enabled: false` is an immutable property across `TradeLensAppRuntime` and `RuntimeHealthCoordinator`.

---

### 3.5 Area 5: TLS & Transport Readiness Enforcement

#### The 6 Mandatory Conditions for `remote_available`
In `backend/app/runtime/health_and_safety.py` (lines 728–737):
```python
remote_available = (
    remote_mode_enabled
    and tls_enabled
    and owner_initialized
    and self.backend_healthy
    and not self.owner_shutdown_requested
    and self.vpn_connected
)
```

| Security Gate | Evaluated Property | Purpose |
| :--- | :--- | :--- |
| 1. `remote_mode_enabled` | `mgr.remote_mode_enabled == True` | Remote access mode explicitly enabled by operator flag/config. |
| 2. `tls_enabled` | `mgr.tls_enabled == True` | Transport socket wrapped in TLS 1.2+ (`wrap_server_tls`). Plaintext HTTP over VPN refused. |
| 3. `owner_initialized` | `bool(mgr.owner_hash_hex)` | Owner secret initialized to control device approvals/revocations. |
| 4. `backend_healthy` | `self.backend_healthy == True` | Core engine HTTP server and database operating nominally. |
| 5. `not owner_shutdown_requested` | `not self.owner_shutdown_requested` | Immediate kill-switch / shutdown flag is not asserted. |
| 6. `vpn_connected` | `self.vpn_connected == True` | Tailscale daemon running with corroborated local interface binding. |

If **any single condition** is false, `remote_available` is strictly `False`.

#### Transport Binding Safeguards
- In `backend/app/runtime/security.py` (`is_allowed_bind_host` / `validate_bind_host`):
  - Binding to public wildcards (`0.0.0.0`, `::`) raises `RefusePublicBindError`.
  - Binding to standard LAN interfaces (`192.168.x.x`, `10.x.x.x`) raises `RefusePublicBindError` (`UNAPPROVED_PRIVATE_LAN_BIND_FORBIDDEN`).
  - Listeners may bind **strictly** to loopback (`127.0.0.1`, `::1`) or the approved Tailscale interface (`100.94.158.50`).
  - When binding to a non-loopback Tailscale interface, TLS certificate and `0600` private key are mandatory (`wrap_server_tls`).

---

## 4. Automated Regression & Test Evidence

The complete test suite verifies that all security gates, fail-closed handlers, and VPN detection probes function correctly:

```
======================================================================
Targeted Test Suite Summary:
----------------------------------------------------------------------
1. test_vpn_detection_and_health_classification.py ...... 11/11 PASSED
   - Valid IP bound locally -> connected: True
   - Invalid IP -> connected: False (no valid address assigned)
   - Unbound IP -> connected: False (not bound to local interface)
   - Stopped daemon / CLI error -> connected: False
   - Timeout / malformed JSON -> connected: False
   - Subprocess TTL cache (10s) -> 5 calls = 1 subprocess execution
   - Cache expiry -> fresh probe executed
   - Local-only mode -> no VPN_DISCONNECTED failure reason
   - Remote mode with VPN down -> VPN_DISCONNECTED in failure reasons
   - Remote mode with VPN up, TLS missing -> remote_available: False
   - Owner shutdown / backend down -> remote_available: False

2. test_remote_access_security_audit.py ................. 21/21 PASSED
   - Ledger remote read isolation verified (403 ENDPOINT_NOT_AUTHORIZED_FOR_REMOTE)
   - Ledger mutation routes owner-only (403 HOME_OWNER_ONLY_OPERATION)
   - Session IP binding & proxy header forgery rejection verified
   - ECDSA P-256 asymmetric authentication handshake verified

3. test_home_mac_runtime_and_remote_availability.py ..... 10/10 PASSED
   - Power policy, sleep invalidation & availability gates verified

4. test_broker_integration_and_data_status.py ............ 7/7 PASSED
   - Scan sentiment fail-closed to UNAVAILABLE verified

5. test_stage_b_setup_and_mise.py ....................... 17/17 PASSED
   - Setup wizard & task runner verified

6. test_api.py (Core Smoke Test) ......................... 3/3 PASSED
   - Black-Scholes Greeks, scanner & veto gate verified

----------------------------------------------------------------------
Full Backend Test Suite: 511 / 511 PASSED (0 failures, 0 errors, 77.3s)
======================================================================
```

---

## 5. Dataset Integrity & Environment Hygiene

All dataset checkpoints and environment protections were re-verified:

| Artifact | Checksum / Mode | Verification Result |
| :--- | :--- | :--- |
| `data/checkpoints/checkpoint_nifty_2026-11-02_2026-11-06.json` | `3be81f5e3ef7955343cadc43bc6e438285de070fd78d530610ea7b3276917adf` | **MATCH** |
| `data/checkpoints/raw_nifty_2026-11-02_2026-11-06_chunk_0.json` | `9c7008c81e2045e6fc52fc5a197cf9891d30e45d38d9f342b03a013365fa0065` | **MATCH** |
| `data/historical/spot/NIFTY/manifests/manifest_nifty_69ca9b77.json` | `bd0ae4959ee8d3ed5c9bea5877343f74883894d71651a74bbfc19fd8d8943d34` | **MATCH** |
| `data/historical/spot/NIFTY/year=2026/month=11/candles_NIFTY_2026_11.csv` | `2f3010fbca42bebbd0c7ce5c8876aa7a954c1bca48a304fd2758c906ce7ebde0` | **MATCH** |
| `.env` File Attributes | Mode `0600` (`-rw-------@`), 193 bytes | **UNTOUCHED / UNREAD** |

- **Zero network calls** to Angel One or third-party APIs were initiated.
- **Order execution** remains permanently disabled.
- **No background daemons** or LaunchAgents were started.
- **No Tailscale grants** or ACL changes were applied.

---

## 6. Readiness for Subsequent Access-Policy Phase

The Home Mac codebase is fully prepared for a narrowly scoped Tailscale access-policy phase:

1. **Prerequisite Satisfied:** VPN detection accurately reflects Tailscale status without bypassing application security.
2. **Protection Confirmed:** Packet delivery from Office Mac (`100.95.157.49`) will encounter strict HTTP authentication, IP binding, and default-deny route allowlists.
3. **Sensitive Data Isolated:** `/api/ledger` is completely blocked from remote access.
4. **Mutations Locked:** All owner operations require local loopback execution.

---

## 7. Final Verdict

**`VPN_INTEGRATION_AND_REMOTE_AUTHORIZATION_VERIFIED`**

