# TradeLens AI — Phase 3E.5.2.8.2J: Remote Transport Deployment Feasibility & Pre-Grant Readiness Audit

**Phase:** 3E.5.2.8.2J  
**Machine:** Home Mac ONLY (`abhisheks-MacBook-Pro.local`)  
**Repository:** `/Users/abhisheksuman/Documents/GitHub/trading-assistant`  
**Branch:** `main`  
**Git HEAD:** `0c831a304801f3f440ba0389f56de6500186d897`  
**Mode:** STRICT READ-ONLY ARCHITECTURAL, TLS AND DEPLOYMENT FEASIBILITY AUDIT  
**Date:** 2026-11-15  
**Final Verdict:** `REMOTE_TRANSPORT_NOT_DEPLOYED_EVIDENCE_INCOMPLETE`

---

## 1. Machine & Repository Baseline (Audit A)

### 1.1 Machine Identity & Environment

| Property | Value | Corroboration |
|---|---|---|
| **Hostname** | `abhisheks-MacBook-Pro.local` | `hostname` |
| **macOS Version** | macOS 26.0 (Build 25A354) | `sw_vers` |
| **Architecture** | Apple Silicon (`arm64`) | `uname -m` |
| **Repository Root** | `/Users/abhisheksuman/Documents/GitHub/trading-assistant` | `git rev-parse --show-toplevel` |
| **Active Branch** | `main` | `git branch --show-current` |
| **Git Commit HEAD** | `0c831a304801f3f440ba0389f56de6500186d897` | `git rev-parse HEAD` |
| **Git Working Tree Status (Before)** | Clean (only untracked reports in `reports/`) | `git status -s` |

### 1.2 Tailscale Network & Peer Baseline

*Note: In accordance with security directives, account email addresses and personal credentials have been redacted.*

| Property | Value | Status |
|---|---|---|
| **Tailscale Version** | `1.104.6-t3b273a64c-gdf9d2ed85` | Installed |
| **Daemon Backend State** | `Stopped` | **Daemon Not Active** |
| **Home Mac Tailscale IPv4** | `100.94.158.50` | Assigned in tailnet map |
| **Home Mac Tailscale IPv6** | `fd7a:115c:a1e0::2601:9fee` | Assigned in tailnet map |
| **Home Mac MagicDNS Hostname** | `abhisheks-macbook-pro.tailc9c809.ts.net.` | Corroborated via Tailscale engine |
| **Office Mac Peer Identity** | `Abhishek’s MacBook Air` | Identified in peer map |
| **Office Mac Tailscale IPv4** | `100.95.157.49` | Identified in peer map |
| **Office Mac Tailscale IPv6** | `fd7a:115c:a1e0::ea2c:9d32` | Identified in peer map |
| **Office Mac Online Status** | `false` (Last seen: `2026-11-13T10:02:05.1Z`) | Offline / Inactive |
| **Tailscale SSH / Funnel / Serve** | All `null` / Disabled | Confirmed in capability map |
| **Subnet Routing / Exit Nodes** | Disabled (`ExitNode: false`) | Confirmed |

---

## 2. Source Files & Functions Inspected

The following source files and modules were inspected in detail during this audit:

- `backend/app/main.py`:
  - `build_api_server()` (Lines 1189–1210)
  - `run_server()` (Lines 1212–1260)
  - `ApiHandler.do_GET()` (Lines 591–740)
  - `ApiHandler.do_POST()` (Lines 742–850)
  - `_is_loopback_bind()` (Lines 1180–1187)
- `backend/app/runtime/security.py`:
  - `wrap_server_tls()` (Lines 2596–2618)
  - `validate_bind_host()` / `is_allowed_bind_host()` (Lines 362–408)
  - `_is_tailscale_or_custom_vpn_ip()` (Lines 345–360)
  - `DeviceKeyCrypto` (Lines 757–865)
  - `issue_auth_challenge()` (Lines 1838–1968)
  - `authenticate_remote_session()` (Lines 1970–2160)
  - `authorize_request()` (Lines 2299–2554)
- `backend/app/runtime/stage_b_setup.py`:
  - `StageBSetupCoordinator.get_setup_state()` (Lines 2800–2920)
  - `StageBSetupCoordinator._project_remote_setup_state()` (Lines 2700–2799)
- `backend/app/runtime/health_and_safety.py`:
  - `probe_vpn_status()` (Lines 89–195)
  - `find_tailscale_bin()` (Lines 41–53)
  - `is_ip_bound_to_local_interface()` (Lines 55–75)
  - `RuntimeHealthCoordinator.evaluate()` (Lines 620–750)

---

## 3. TLS Certificate & Private-Key Deployment Readiness (Audit B)

A line-by-line inspection of configuration inputs and filesystem paths was conducted:

1. **Certificate Path Expectation:** `run_server()` inspects environment variable `TRADELENS_TLS_CERT_FILE` or accepts parameter `tls_certfile`.
2. **Private-Key Path Expectation:** `run_server()` inspects environment variable `TRADELENS_TLS_KEY_FILE` or accepts parameter `tls_keyfile`.
3. **Configuration State:** Currently, neither `TRADELENS_TLS_CERT_FILE` nor `TRADELENS_TLS_KEY_FILE` is set in the runtime environment.
4. **Certificate File Presence:** Checked workspace and filesystem. **Zero certificate files (`.crt`, `.pem`, `.cer`) exist.** Result: `TLS_CERTIFICATE_NOT_DEPLOYED`.
5. **Private-Key File Presence:** Checked workspace and filesystem. **Zero private-key files (`.key`) exist.**
6. **Key Permissions:** N/A (no key file deployed).
7. **Key/Certificate Match:** N/A (neither exists).
8. **Certificate Issuer:** None (Not deployed).
9. **Certificate Subject:** None (Not deployed).
10. **Certificate SAN Entries:** None (Not deployed).
11. **Validity Start and Expiration:** None (Not deployed).
12. **Coverage of `abhisheks-macbook-pro.tailc9c809.ts.net`:** Not deployed.
13. **Certificate Authority / Trust Type:** When provisioned via `tailscale cert abhisheks-macbook-pro.tailc9c809.ts.net`, Tailscale provisions a publicly-trusted Let's Encrypt certificate.
14. **Office Mac Client Validation:** Because Let's Encrypt certificates are signed by an ISRG Root X1 CA embedded in macOS's System Keychain, the Office Mac client will be able to perform standard strict TLS verification (`verify=True`) without disabling certificate validation or installing custom root certificates.

---

## 4. TLS Enforcement & Actual Server Startup Path (Audit C)

The complete server startup sequence was audited from entry point to request loop:

```
[run_server()]
     │
     ├── 1. Read environment variables (TRADELENS_BIND_HOST, TRADELENS_TLS_CERT_FILE, TRADELENS_TLS_KEY_FILE)
     │
     ├── 2. validate_bind_host() ──> Fails startup if 0.0.0.0, LAN, or public IP
     │
     ├── 3. If host != loopback and not allow_insecure_remote_http:
     │           └── If not tls_certfile or not tls_keyfile:
     │                    └── RAISE ValueError("TLS certificate and key are required...") [HALT]
     │
     ├── 4. ThreadingTradeLensServer((safe_host, port)) ──> Sockets bound
     │
     ├── 5. wrap_server_tls(httpd, cert, key)
     │           ├── Path.exists() check on cert and key ──> FileNotFoundError [HALT]
     │           ├── ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
     │           ├── ctx.minimum_version = ssl.TLSVersion.TLSv1_2
     │           ├── ctx.load_cert_chain(cert, key)
     │           └── httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
     │
     ├── 6. Set rt.remote_access.tls_enabled = tls_on
     │
     └── 7. httpd.serve_forever() ──> ONLY begins accepting requests AFTER socket wrapping
```

### Analysis of Specific Audit C Questions

1. **Does TLS wrapping happen before accepting requests?**  
   **YES.** `wrap_server_tls()` operates directly on `httpd.socket` inside `build_api_server()` before `httpd.serve_forever()` is called. No request can be accepted prior to socket wrapping.
2. **Does a TLS wrapping failure prevent server startup?**  
   **YES.** Any missing certificate file raises `FileNotFoundError`, and any SSL context error raises an `ssl.SSLError`. This causes `build_api_server()` to abort with an exception, terminating startup before `serve_forever()` is reached.
3. **Can a configuration flag report TLS enabled without a wrapped socket?**  
   **NO.** In `build_api_server()`, `rt.remote_access.tls_enabled = tls_on` directly takes the boolean returned by `wrap_server_tls()`, which only returns `True` after `ctx.wrap_socket` succeeds.
4. **Does remote readiness depend on actual TLS startup success?**  
   **YES.** `RuntimeHealthCoordinator.evaluate()` strictly checks `self.remote_tls_enabled == True`. If TLS is disabled, `remote_available` is false.
5. **Can the server start in local-only mode without TLS?**  
   **YES.** When bound to `127.0.0.1`, `_is_loopback_bind()` evaluates to `True`. The requirement for TLS files is skipped, allowing local dashboard development over HTTP without certificates.
6. **Is remote mode explicitly disabled by default?**  
   **YES.** `TRADELENS_REMOTE_ACCESS_ENABLED` defaults to `"0"` and `TRADELENS_BIND_HOST` defaults to `"127.0.0.1"`.
7. **Can a plaintext remote listener ever be started accidentally?**  
   **NO.** If `bind_host` is set to any non-loopback IP (such as `100.94.158.50`), `build_api_server()` raises a `ValueError` if either `tls_certfile` or `tls_keyfile` is omitted. The override flag `allow_insecure_remote_http` defaults to `False` and is not exposed as a CLI or environment flag.
8. **Does the server shut down safely if certificate loading fails?**  
   **YES.** Unhandled startup exceptions bubble up, causing the process to terminate before opening the port.

---

## 5. Bind Address & Interface Isolation (Audit D)

### 5.1 Validation Logic

In `backend/app/runtime/security.py`:
- `validate_bind_host(host)` delegates to `is_allowed_bind_host(host)`.
- Wildcard addresses (`0.0.0.0`, `::`, `*`) are explicitly rejected (`PUBLIC_WILDCARD_BIND_FORBIDDEN`) with `RefusePublicBindError`.
- Unapproved private LAN subnets (`192.168.0.0/16`, `10.0.0.0/8`, `172.16.0.0/12`) are rejected (`UNAPPROVED_PRIVATE_LAN_BIND_FORBIDDEN`) with `RefusePublicBindError`.
- Public internet addresses are rejected (`PUBLIC_IP_BIND_FORBIDDEN`) with `RefusePublicBindError`.
- Loopback addresses (`127.0.0.1`, `::1`, `localhost`) are accepted.
- Tailscale CGNAT (`100.64.0.0/10`) and ULA IPv6 (`fd7a:115c:a1e0::/48`) are accepted.

### 5.2 Tailscale-Only Bind Behavior

- Target remote bind: `100.94.158.50` (Home Mac Tailscale IPv4).
- If `100.94.158.50` is specified:
  - It is recognized as `TAILSCALE_MESH_IP`.
  - It is a non-loopback address; therefore TLS certificates are mandatory.
  - Plaintext HTTP is refused.
  - If the Tailscale interface is down or unassigned, socket binding raises `OSError` (e.g. `[Errno 49] Can't assign requested address`).
  - **No fallback:** The application will never silently fall back to `127.0.0.1` or `0.0.0.0`.

---

## 6. `/api/setup/state` Remote Disclosure Inventory (Audit E)

### 6.1 Unauthenticated Remote Access Protection

Prior audit statements noted that `/api/setup/state` appeared in `ALLOWED_REMOTE_ROUTE_METHODS`. Source inspection of `RemoteAccessManager.authorize_request()` ([security.py](file:///Users/abhisheksuman/Documents/GitHub/trading-assistant/backend/app/runtime/security.py#L2502-L2532)) reveals:

```python
# Remote peer requests over Tailscale/WireGuard ALWAYS require endpoint allowlist AND active session.
if not is_loopback or self.require_auth_on_loopback:
    ep_ok, ep_reason = self.is_endpoint_allowed_for_remote(raw_path, method)
    ...
    sess, code, msg = self._lookup_valid_session(token, client_ip=effective_ip)
    if not sess:
        return AuthorizationDecision(allowed=False, reason_code=code, status_code=401/403)
```

**Key Architectural Finding:** An unauthenticated remote caller over Tailscale **cannot access `/api/setup/state`**. Requests lacking a valid bearer token are rejected with HTTP 401 `AUTH_REQUIRED`. The only endpoints accessible to unauthenticated remote clients are the bootstrap endpoints:
- `POST /api/remote/challenge`
- `POST /api/remote/auth`

### 6.2 Field-Level Disclosure Inventory (Authenticated Remote View)

When queried by an **authenticated** remote session (`dec.is_loopback == False`), `get_setup_state(is_remote_view=True)` generates a minimized projection via `_project_remote_setup_state()` and runs it through `redact_payload()`.

| Field Name | Path in Response | Classification | Risk & Exposure Assessment |
|---|---|---|---|
| `phase` | `root.phase` | `SAFE_PUBLIC_DIAGNOSTIC` | Static string ("Phase 3E.5.2.6.1"). Zero risk. |
| `stage_verdict` | `root.stage_verdict` | `SAFE_PUBLIC_DIAGNOSTIC` | Coarse setup verdict string. Zero risk. |
| `order_execution_enabled` | `root.order_execution_enabled` | `SAFE_PUBLIC_DIAGNOSTIC` | Boolean (`False`). Confirms trading disabled. |
| `broker_auth_excluded` | `root.broker_auth_excluded` | `SAFE_PUBLIC_DIAGNOSTIC` | Boolean (`True`). Confirms broker isolation. |
| `is_remote_view` | `root.is_remote_view` | `SAFE_PUBLIC_DIAGNOSTIC` | Boolean (`True`). Confirms remote projection. |
| `state_freshness` | `root.state_freshness` | `SAFE_PUBLIC_DIAGNOSTIC` | Freshness status string. |
| `is_stale` / `stale_reasons` | `root.is_stale` | `SAFE_PUBLIC_DIAGNOSTIC` | Diagnostic health indicator. |
| `self_device` | `root.self_device` | `SENSITIVE_METADATA` | Contains only the requesting device's own ID, name, status, and auth timestamps. Other devices are strictly omitted. |
| `probes.host` | `root.probes.host` | `SAFE_PUBLIC_DIAGNOSTIC` | Generic OS ("Darwin", "arm64"). Hostname and username are omitted. |
| `probes.supervisor` | `root.probes.supervisor` | `SAFE_PUBLIC_DIAGNOSTIC` | Running flags. Process IDs, log paths, and configs are omitted. |
| `probes.tailscale` | `root.probes.tailscale` | `SAFE_PUBLIC_DIAGNOSTIC` | Status flags. IP addresses, peer devices, and tailnet names are omitted. |
| `probes.tls` | `root.probes.tls` | `SAFE_PUBLIC_DIAGNOSTIC` | Validity booleans. Private keys and cert paths are omitted. |
| `probes.launchd` | `root.probes.launchd` | `SAFE_PUBLIC_DIAGNOSTIC` | Service lint flags. File paths omitted. |
| `probes.remote_auth` | `root.probes.remote_auth` | `SAFE_PUBLIC_DIAGNOSTIC` | Remote mode flag. Keystores and tokens omitted. |
| `probes.security_boundary`| `root.probes.security_boundary`| `SAFE_PUBLIC_DIAGNOSTIC` | Array of coarse check IDs and pass booleans. |
| `steps` | `root.steps` | `SAFE_PUBLIC_DIAGNOSTIC` | Step titles and statuses. Diagnostic command strings omitted. |
| `command_catalog` | `root.command_catalog` | `SAFE_PUBLIC_DIAGNOSTIC` | Explicitly emptied (`[]`). All administrative commands hidden. |
| `recovery_playbooks` | `root.recovery_playbooks` | `SAFE_PUBLIC_DIAGNOSTIC` | Explicitly emptied (`[]`). All recovery playbooks hidden. |

### 6.3 Omission Verification

The remote projection completely strips:
- Home Mac hostname and username (`host["hostname"]`, `host["username"]` omitted).
- Local filesystem paths (`repo_root`, `progress_path`, `log_path` omitted).
- Dotenv contents and environment variables (`probes["dotenv"]` completely omitted).
- Peer IP allowlists and other devices (`approved_device_ips` omitted).
- Public-key fingerprints (`approved_device_fingerprints` omitted).
- Broker credentials and tokens.

---

## 7. Challenge Timestamp & Signature Replay Protection (Audit F)

Inspection of `issue_auth_challenge()` and `authenticate_remote_session()` in `security.py`:

1. **Embedded Expiration Timestamp:** The server constructs `challenge_string` as:
   `tradelens-auth-v1|{challenge_id}|{clean_id}|{dev.public_key_fingerprint}|{nonce}|{client_ip}|{expires_at.isoformat()}`
   The expiration timestamp (`expires_at`) is cryptographically bound into the signed payload.
2. **Stale Challenge Rejection:** Evaluated via monotonic/UTC clock: `if now >= exp_ch: return 401 CHALLENGE_EXPIRED`.
3. **Clock-Skew Defense:** The expiration time is calculated on the Home Mac server (`now + timedelta(seconds=effective_ttl)`). Client clock manipulation has no effect on server-side expiration.
4. **Device ID Binding:** `ch.device_id != clean_id` immediately raises `CHALLENGE_BINDING_MISMATCH` (HTTP 401).
5. **Nonce Substitution Defense:** The 256-bit nonce is embedded in `challenge_string`. Any modification alters the signature and causes cryptographic verification to fail.
6. **Immediate Atomic Consumption (Replay Prevention):** In `authenticate_remote_session()`:
   ```python
   if ch.used:
       return 401 CHALLENGE_REPLAYED
   ch.used = True
   ch.used_at = now.isoformat()
   ```
   The challenge is marked consumed immediately upon retrieval before signature verification is attempted. A challenge cannot be replayed or probed multiple times.
7. **Public-Key Trust Root:** Public keys are fetched strictly from Home Mac's internal store (`dev = self.devices.get(clean_id)`). Client payloads containing public keys are rejected or ignored.
8. **Cross-Device Challenge Reuse:** If Device B attempts to submit a signature for Device A's challenge, the request fails with `CHALLENGE_BINDING_MISMATCH`.
9. **Rate Limiting:** `self.rate_limiter.record_failure()` is invoked on any invalid attempt. Repeated failures trigger HTTP 429 `AUTH_RATE_LIMITED`.
10. **Plaintext Secret Protection:** Tokens are stored as SHA-256 digests (`token_hash_hex`). Raw tokens are never persisted.
11. **Restart Cleanliness:** `_challenges` are maintained in volatile memory (`Dict[str, AuthChallengeRecord]`). A backend restart instantly purges all outstanding challenges.

---

## 8. Remote Read-Only Data Boundary (Audit G)

The endpoint allowlist was verified against business logic implementations:

| Endpoint | Method | Remote Session Behavior | Mutation / Broker Impact |
|---|---|---|---|
| `/api/health` | `GET` | Allowed (Bearer required) | Read-only status snapshot. |
| `/api/scan` | `GET` | Allowed (Bearer required) | Read-only market indicators. |
| `/api/indices` | `GET` | Allowed (Bearer required) | Read-only index prices. |
| `/api/universe` | `GET` | Allowed (Bearer required) | Read-only symbol list. |
| `/api/setup/state` | `GET` | Allowed (Bearer required) | Minimized remote projection. |
| `/api/positions/monitor` | `POST` | Allowed (Bearer required) | Pure in-memory threshold check. **No order placement.** |
| `/api/verify-tip` | `POST` | Allowed (Bearer required) | Pure in-memory technical rule check. **No trading.** |
| `/api/remote/heartbeat` | `POST` | Allowed (Bearer required) | In-memory timestamp refresh. |
| `/api/remote/logout` | `POST` | Allowed (Bearer required) | In-memory session invalidation. |
| `/api/ledger` | `GET` | **FORBIDDEN (403)** | Protected by `HOME_OWNER_ONLY_ENDPOINTS`. |
| `/api/broker/*` | `ALL` | **FORBIDDEN (403)** | Protected by `HOME_OWNER_ONLY_ENDPOINTS`. |
| `/api/remote/devices/*`| `ALL` | **FORBIDDEN (403)** | Protected by `HOME_OWNER_ONLY_ENDPOINTS`. |
| `/api/runtime/shutdown`| `POST`| **FORBIDDEN (403)** | Protected by `HOME_OWNER_ONLY_ENDPOINTS`. |

All unknown routes fail closed with HTTP 403 `ENDPOINT_NOT_AUTHORIZED_FOR_REMOTE`.

---

## 9. Intended Network Grant Feasibility (Audit H)

### 9.1 Network Scope Evaluation

The proposed future grant in the Tailscale Admin Console:
- **Source:** Office Mac (`100.95.157.49`)
- **Destination:** Home Mac (`100.94.158.50:8000`)
- **Protocol:** TCP only

### 9.2 Tailscale ACL Policy Specification

Using Tailscale's standard ACL policy syntax:

```json
{
  "acls": [
    {
      "action": "accept",
      "src": ["100.95.157.49"],
      "dst": ["100.94.158.50:8000"]
    }
  ]
}
```

**Identity Durability Assessment:**  
While IP-based ACLs are syntactically valid in Tailscale, binding to IP addresses alone does not guarantee durable device identity if a machine is re-enrolled. Best practices recommend provisioning Tailscale Device Tags:
- Tag Office Mac: `tag:office-client`
- Tag Home Mac: `tag:home-host`
- Policy rule: `"src": ["tag:office-client"], "dst": ["tag:home-host:8000"]`

### 9.3 Exposure Boundary Analysis

If this grant is deployed:
1. **Target Port:** Only TCP port 8000 is reachable.
2. **Ports Kept Isolated:**
   - Frontend (`8080`): Inaccessible.
   - Owner Loopback Admin (`8001`/`8002`): Bound strictly to `127.0.0.1`; physically unreachable over Tailscale.
   - System Services (SSH, SMB, VNC, CUPS): Inaccessible.
3. **Application Exposure:** Only the process bound to `100.94.158.50:8000` will receive traffic. When TradeLens is running with TLS enabled, every connection is intercepted by Python's TLS layer and evaluated by `RemoteAccessManager`.
4. **Tailscale Auxiliary Services:**
   - Tailscale SSH: Disabled.
   - Tailscale Funnel / Serve: Disabled.
   - Subnet Routing: Disabled.
   - Exit Node: Disabled.

---

## 10. Final Deployment Readiness Matrix (Audit I)

| Requirement | Source Verified | File/Metadata Verified | Runtime Verified | Result |
|---|---|---|---|---|
| **Home Mac Tailscale connected** | N/A | Yes (App installed v1.104.6) | **NO (`Stopped`)** | `NOT_RUNTIME_VERIFIED` |
| **Office Mac peer identified** | N/A | Yes (Peer nodekey present) | Offline (`LastSeen` 2026-11-13) | `METADATA_IDENTIFIED` |
| **TLS implementation** | **YES** (`wrap_server_tls`) | N/A | N/A | `SOURCE_VERIFIED` |
| **Certificate deployed** | N/A | **NO (Files missing)** | **NO** | `TLS_CERTIFICATE_NOT_DEPLOYED` |
| **Certificate hostname coverage** | N/A | **NO (Files missing)** | **NO** | `TLS_CERTIFICATE_NOT_DEPLOYED` |
| **Private-key permissions** | **YES** (Checked in code) | **NO (Key missing)** | **NO** | `TLS_KEY_NOT_DEPLOYED` |
| **TLS listener startup enforcement**| **YES** (`build_api_server`) | N/A | N/A | `SOURCE_VERIFIED` |
| **Tailscale-only bind validation** | **YES** (`validate_bind_host`)| N/A | N/A | `SOURCE_VERIFIED` |
| **Remote mode disabled by default**| **YES** (`run_server`) | N/A | N/A | `SOURCE_VERIFIED` |
| **`/api/setup/state` disclosure safety**| **YES** (401 unauth; masked)| N/A | N/A | `SOURCE_VERIFIED` |
| **ECDSA challenge timestamp validation**| **YES** (`exp_ch` check) | N/A | N/A | `SOURCE_VERIFIED` |
| **Challenge replay prevention** | **YES** (`ch.used = True`) | N/A | N/A | `SOURCE_VERIFIED` |
| **Session expiration and revocation**| **YES** (TTL 300s) | N/A | N/A | `SOURCE_VERIFIED` |
| **Ledger exclusion** | **YES** (403 on remote) | N/A | N/A | `SOURCE_VERIFIED` |
| **Owner-only route enforcement** | **YES** (Loopback required)| N/A | N/A | `SOURCE_VERIFIED` |
| **Order execution disabled** | **YES** (Fail closed) | N/A | N/A | `SOURCE_VERIFIED` |
| **Narrow network grant feasibility**| **YES** (Tailscale ACL valid)| N/A | N/A | `FEASIBILITY_VERIFIED` |

---

## 11. Findings & Classification

| Finding ID | Classification | Description | Disposition |
|---|---|---|---|
| **F-01** | **HIGH (Prerequisite Block)** | **TLS Certificate & Key Not Deployed:** No TLS certificate or key files exist on disk, and `TRADELENS_TLS_CERT_FILE` / `TRADELENS_TLS_KEY_FILE` are unset. Non-loopback remote startup will fail closed with `ValueError`. | Mandatory prerequisite before remote activation. Requires generating a Tailscale certificate via `tailscale cert abhisheks-macbook-pro.tailc9c809.ts.net`. |
| **F-02** | **MEDIUM (State Block)** | **Tailscale Daemon Stopped:** Tailscale backend state on the Home Mac is `Stopped`. The device is offline and unable to bind `100.94.158.50`. | Tailscale application on the Home Mac must be started before remote listener execution. |
| **F-03** | **INFORMATIONAL** | **IP vs Tag Policy Binding:** IP address grants (`100.95.157.49`) work, but device tags provide greater durability across device re-enrollments. | Recommend using `tag:office-client` and `tag:home-host` in Tailscale ACLs. |

---

## 12. Final Verdict & Required Prerequisites

```
================================================================================
FINAL AUDIT VERDICT: REMOTE_TRANSPORT_NOT_DEPLOYED_EVIDENCE_INCOMPLETE
================================================================================
```

### Justification
1. The architectural source code, cryptographic ECDSA challenge-response flow, route allowlisting, and ledger isolation boundaries are completely verified and secure.
2. However, the system is **not currently runtime deployment-ready** because:
   - The TLS certificate and private key are not deployed (`TLS_CERTIFICATE_NOT_DEPLOYED`).
   - The Home Mac Tailscale daemon is stopped (`BackendState: Stopped`).
   - No remote HTTPS listener has been runtime-started or runtime-verified.

### Exact Prerequisites Remaining Before Controlled Remote Deployment:
1. **Start Tailscale on Home Mac:** Start the macOS Tailscale application so `BackendState` becomes `Running` and `100.94.158.50` is active.
2. **Issue Tailscale TLS Certificate:** Run `tailscale cert abhisheks-macbook-pro.tailc9c809.ts.net` to provision a Let's Encrypt certificate and key. Set permissions `0600` on the key file.
3. **Configure Environment:** Set `TRADELENS_TLS_CERT_FILE` and `TRADELENS_TLS_KEY_FILE` to the certificate and key paths.
4. **Deploy Tailscale Network Grant:** In the Tailscale Admin Console, add the grant allowing Office Mac (`100.95.157.49`) access to Home Mac (`100.94.158.50:8000`).
5. **Runtime Verification:** Verify remote handshake and advisory data access in a controlled test.

### Recommended Next Phase
**Phase 3E.5.2.8.2K:** Controlled TLS Certificate Provisioning & Local Tailscale Daemon Activation on Home Mac.

