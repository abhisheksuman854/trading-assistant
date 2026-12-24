# TradeLens AI — Engineering & Safety Standard

Repository: `/Users/abhisheksuman/Documents/GitHub/trading-assistant`

## 1. Non-Negotiable Operating & Safety Rules

1. **₹0 & Local-First Architecture:** Operate strictly on free public NSE EOD archives and local JSON/CSV storage (`runtime_state/`, `~/Library/Application Support/TradeLens AI/research/`).
2. **No Paid Dependencies:** Do not introduce mandatory paid APIs, cloud databases, or paid SaaS subscriptions.
3. **Order Execution Permanently Disabled:** `order_execution_enabled` MUST remain `False` at all times.
4. **Read-Only Broker Policy:** Broker integrations (Angel One REST/WebSocket) are strictly read-only for market data and diagnostics.
5. **No Fabricated Market Evidence:** Never synthesize prices, indicators, delivery percentages, scores, or timestamps.
6. **Explicit Evidence States:** Missing history, disconnected feeds, or absent archive entries must surface explicit `UNAVAILABLE`, `INSUFFICIENT_HISTORY`, or `ABSENT_FROM_ARCHIVE` states.
7. **Fail-Closed Error Handling:** Validate inputs at API boundaries (`400` on invalid parameters) and fail closed on missing/corrupt data.
8. **No Swallowed Exceptions or False-Positive Success:** Never use silent `except: pass` blocks, and never report "Saved" or "Verified" before backend/disk confirmation.
9. **Backward-Compatible Schemas:** Preserve existing API response keys and persistence schemas when adding new fields.
10. **Atomic Persistence:** Persist local state (`runtime_state/*.json`) via temporary file write + `os.replace`.
11. **No Auto Broker Auth Across Restarts:** Startup must never assume prior Angel One JWT validity; explicit owner authentication is required.
12. **Secret Protection:** Never read, print, log, or commit `.env`, Keychain secrets, JWTs, refresh tokens, or TOTP secrets.

## 2. Git, Runtime & Refactoring Boundaries

13. **Preserve Existing Git Changes:** Never run `git reset`, `git clean`, `git stash`, `git checkout`, `git rebase`, or `git commit --amend` over existing work.
14. **No Unapproved Commits or Pushes:** Do not stage, commit, or push without explicit user approval.
15. **No Unapproved Runtime Restarts:** Do not stop, signal, or restart the TradeLens supervisor, backend, frontend, or Firestore emulator without explicit user approval.
16. **Consumer-Boundary Testing:** Test actual HTTP/API routes and persistence round-trips, not only isolated internal helpers.
17. **Browser Verification for UI Changes:** Verify UI changes in the live browser (desktop/mobile as applicable) with zero console errors, or provide exact manual verification steps if browser automation is unavailable.
18. **No Cosmetic-Only Refactoring:** Do not move, rename, or reorganize files purely for visual symmetry without measurable engineering benefit.

## 3. Mandatory Post-Change Verification Gate

Before marking any task complete:
1. Inspect all callers of modified shared functions, endpoints, or schemas.
2. Test the actual consumer boundary (HTTP route / persistence round-trip).
3. Verify consecutive updates, idempotency, and cleanup where state is mutated.
4. Verify loading, success, and error/unavailable states.
5. Run targeted `unittest` suites using `PYTHONPATH=".:backend" backend/.venv/bin/python3.12 -B -m unittest ...` (do not install unapproved packages).
6. Perform browser smoke verification for any frontend change.
