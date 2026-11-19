# TradeLens AI — Milestone P1.1 Independent Product Acceptance & Research Integrity Audit

**Audit Date:** 2026-11-19T20:45:00+05:30  
**Phase:** Milestone P1.1 (Independent Acceptance Audit)  
**Machine:** Home Mac ONLY (`abhisheks-MacBook-Pro.local`)  
**Repository:** `/Users/abhisheksuman/Documents/GitHub/trading-assistant`  
**Branch:** `main`  
**Audit HEAD:** `cf4d07342a3aaeb0a8f93deefc2418bd89bf97fc`  
**Mode:** STRICT READ-ONLY INDEPENDENT AUDIT  
**Deliverable File:** `reports/product_p1_1_independent_acceptance_audit.md`

---

## 1. Executive Summary & Audit Baseline

An independent, rigorous audit was conducted on Milestone P1 ("First Usable NIFTY Research Product") to assess product correctness, historical dataset completeness, backtest and replay integrity, outcome attribution mechanics, and security isolation.

### Final Verdict

```
================================================================================
FINAL VERDICT: P1_REQUIRES_PRODUCT_REMEDIATION
================================================================================
```

### Verdict Justification Summary:
1. **Historical Dataset Incompleteness (Broker Feed Cutoff):** The dataset does not cover the complete regular NSE trading session (09:15–15:30 IST, 375 1m bars). Every session in the verified store contains continuous bars only from 09:15 to 15:14 (360 bars), followed by a 13-to-14-minute gap, and ends with a single isolated post-gap bar at 15:28 or 15:29 (total 361 bars). The final 15 minutes of regular trading (15:15–15:30) and the official 30-minute closing VWAP settlement are unverified and absent.
2. **Attribution & Overlapping Setups Disclosure:** The reported performance metrics on 2026-11-05 (8 setups, 62.5% win rate, +280.84 points) rely on an `INDEPENDENT_SIGNAL_EVENTS` policy where overlapping setups execute concurrently with independent theoretical capital. Setups 1–3 were concurrently active and stopped out together; Setups 4–8 were concurrently active and reached target together. Under a realistic `SINGLE_ACTIVE_SEQUENCE` constraint, only 2 trades would have been executed (1 loss, 1 win, 50.0% win rate, +39.11 net points).
3. **Remote Access Security Regression:** Endpoints `/api/research/sessions`, `/api/research/session`, and `/api/research/replay` were added to `ALLOWED_REMOTE_ROUTE_METHODS` in `backend/app/runtime/security.py`. While unauthenticated remote requests are blocked by session checks, authenticated remote Office Mac sessions can now trigger replay runs and inspect research endpoints. This contradicts the mandate to maintain all Milestone P1 features strictly local-only.
4. **Replay & Mathematical Soundness (Strengths):** The lookahead-free sequential replay, closed-candle MTF resampling, right-side pivot confirmation delay, next-bar open entry geometry, and conservative simultaneous stop-first rule are implemented with exceptional algorithmic rigor.

---

## 2. Historical Dataset Completeness & Session Boundary Analysis

### 2.1 Session Data Coverage Matrix

Every session in `data/historical/spot/NIFTY/year=2026/month=11/candles_NIFTY_2026_11.csv` was programmatically inspected alongside `manifest_nifty_69ca9b77.json`.

| Date | Weekday | First Candle (IST) | Last Candle (IST) | Actual 1m Bars | Expected NSE 1m Bars | Missing 1m Bars | Feed Gap (IST) | Resampled 5m Bars | Resampled 15m Bars | Reported Session O / H / L / C |
|---|---|---|---|---|---|---|---|---|---|---|
| **2026-11-02** | Monday | 09:15:00 | 15:29:00 | 361 | 375 | 14 | 15:14:00 – 15:29:00 (900s) | 73 | 25 | 23222.30 / 23440.80 / 23207.05 / 23440.80 |
| **2026-11-03** | Tuesday | 09:15:00 | 15:29:00 | 361 | 375 | 14 | 15:14:00 – 15:29:00 (900s) | 73 | 25 | 23582.25 / 23810.85 / 23482.80 / 23810.85 |
| **2026-11-04** | Wednesday | 09:15:00 | 15:29:00 | 361 | 375 | 14 | 15:14:00 – 15:29:00 (900s) | 73 | 25 | 23742.25 / 23960.60 / 23696.15 / 23960.60 |
| **2026-11-05** | Thursday | 09:15:00 | 15:28:00 | 361 | 375 | 14 | 15:14:00 – 15:28:00 (840s) | 72 | 24 | 24378.05 / 24579.90 / 24296.30 / 24536.60 |
| **2026-11-06** | Friday | 09:15:00 | 15:29:00 | 361 | 375 | 14 | 15:14:00 – 15:29:00 (900s) | 73 | 25 | 24538.20 / 25030.35 / 24388.05 / 25030.35 |

### 2.2 Root Cause of the 361-Bar Anomaly
- **Expected NSE Session:** 09:15 to 15:30 IST = 375 minutes = 375 one-minute bars.
- **Observed Data:** Exactly 360 continuous 1m bars from 09:15:00 to 15:14:00. At 15:15:00, the Angel One historical API feed stopped delivering continuous bars due to upstream broker feed truncation (`manifest.json`: `"provider_cutoff_cause": "BROKER_HISTORICAL_FEED_INTRADAY_TRUNCATION"`).
- **Isolated Post-Gap Candle:** After a 13-to-14 minute void, a single isolated bar appears at 15:28:00 (on Nov 5) or 15:29:00 (on Nov 2, 3, 4, 6).
- **Asymmetry in 5m and 15m Resampling:**
  - On Nov 2, 3, 4, 6, the isolated candle is at `15:29:00` with `end_time = 15:30:00`. Because `15:30:00 >= 15:30:00`, `MTFReplaySynchronizer` closes a 73rd 5m bar and a 25th 15m bar. However, this bar is synthesized from a single 1m candle after a 14-minute data vacuum.
  - On Nov 5, the isolated candle is at `15:28:00` with `end_time = 15:29:00`. Because `15:29:00 < 15:30:00`, the 5m interval `(15:25, 15:30)` and 15m interval `(15:15, 15:30)` are never completed. Consequently, 2026-11-05 has only 72 5m bars and 24 15m bars.
- **Daily Close & Settlement Semantics:** The reported daily close in the CSV (e.g. `24536.60` on Nov 5) represents the last available tick at 15:28 IST, not the official NSE weighted closing average calculated between 15:00 and 15:30. In the manifest, this is truthfully noted as `"settlement_semantics": "UNVERIFIED"`.

---

## 3. Replay and Look-Ahead Bias Verification

### 3.1 Algorithmic Guarantees Verified

The replay pipeline was audited across `backend/app/core/spot_replay_engine.py`, `backend/app/core/historical_research_service.py`, and `backend/app/core/indicators.py`:

1. **Chronological Ingestion:**
   Candles are streamed sequentially from `HistoricalSpotStore.stream_candles(sym, start_dt, end_dt)`. The session clock advances strictly upon candle ingestion via `engine.clock.advance_to(candle.end_time)`.
2. **Closed-Candle MTF Resampling (`MTFReplaySynchronizer`):**
   Higher timeframe candles (3m, 5m, 15m) are placed in the `data_access` closed store **if and only if** `candle.end_time >= end_dt` (lines 338–344 of `spot_replay_engine.py`). An actively developing higher-timeframe bar is exposed only as an unclosed active candle and cannot trigger completed-bar setup rules.
3. **Right-Side Pivot Confirmation Delay:**
   Market structure pivots (`PivotPoint`) in `backend/app/core/market_structure.py` and `indicators.py` require explicit right-side confirmation bars (`right_bars >= 2` or `3`). A swing high formed at bar $T$ is not confirmed or accessible to setup qualification until bar $T + \text{right\_bars}$. There is zero repainting of past pivots.
4. **Execution at Next-Bar Open:**
   Signals triggered at the close of candle $T$ are queued in `_pending_signals` (lines 427–429 of `spot_outcome_tracker.py`). Execution occurs at the `open` of candle $T+1$ (`NEXT_BAR_OPEN`). Future price action within candle $T+1$ is physically unavailable at the moment of entry.
5. **Entry Invalidation Before Trade Activation:**
   `_activate_pending_signal()` validates `candle.open` against structural stop-loss and target levels. If the open gaps beyond the stop (`c_open <= stop`), the trade is categorized as `ENTRY_INVALIDATED` (`OPEN_BEYOND_STOP`). If it gaps beyond the target, it is categorized as `MISSED_ENTRY`.
6. **Zero Duplicate Setups:**
   Replay events are keyed by timestamp and step index. A single bar cannot produce duplicate setups for the same timeframe.

---

## 4. Outcome & Performance-Statistics Audit

### 4.1 Detailed Breakdown of 2026-11-05 Setups

The 8 qualified bullish setups reported on 2026-11-05 were audited individually:

| Record ID | Signal Time (IST) | Entry Time (IST) | Entry Price | Stop Loss | Target Price | R:R | Exit Time (IST) | Exit Price | Exit Trigger | Bars Held | P&L (Points) | Status |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `spot_out_replay_nifty_1030_000001` | 10:30:00 | 10:31:00 | 24388.30 | 24354.31 | 24442.20 | 1.62 | 10:45:00 | 24354.31 | STOP_LOSS_HIT | 15 | -33.99 | Resolved |
| `spot_out_replay_nifty_1035_000002` | 10:35:00 | 10:36:00 | 24372.85 | 24354.32 | 24442.20 | 3.76 | 10:45:00 | 24354.32 | STOP_LOSS_HIT | 10 | -18.53 | Resolved |
| `spot_out_replay_nifty_1040_000003` | 10:40:00 | 10:41:00 | 24377.80 | 24354.56 | 24442.20 | 2.73 | 10:45:00 | 24354.56 | STOP_LOSS_HIT | 5 | -23.24 | Resolved |
| `spot_out_replay_nifty_1100_000004` | 11:00:00 | 11:01:00 | 24369.10 | 24339.10 | 24442.20 | 2.42 | 12:37:00 | 24442.20 | TARGET_HIT | 97 | +73.10 | Resolved |
| `spot_out_replay_nifty_1105_000005` | 11:05:00 | 11:06:00 | 24374.60 | 24339.28 | 24442.20 | 1.88 | 12:37:00 | 24442.20 | TARGET_HIT | 92 | +67.60 | Resolved |
| `spot_out_replay_nifty_1110_000006` | 11:10:00 | 11:11:00 | 24369.35 | 24339.41 | 24442.20 | 2.44 | 12:37:00 | 24442.20 | TARGET_HIT | 87 | +72.85 | Resolved |
| `spot_out_replay_nifty_1115_000007` | 11:15:00 | 11:16:00 | 24369.25 | 24339.61 | 24442.20 | 2.44 | 12:37:00 | 24442.20 | TARGET_HIT | 82 | +72.95 | Resolved |
| `spot_out_replay_nifty_1125_000008` | 11:25:00 | 11:26:00 | 24372.10 | 24339.74 | 24442.20 | 2.26 | 12:37:00 | 24442.20 | TARGET_HIT | 72 | +70.10 | Resolved |

### 4.2 Critical Findings on Attribution Methodology

1. **Overlapping Positions & Capital Independence:**
   The tracker uses `OverlappingSignalPolicy.INDEPENDENT_SIGNAL_EVENTS`. Each setup is treated as an isolated simulated event.
   - Setups 1, 2, and 3 were simultaneously open between 10:41 and 10:45. At 10:45, a dip to 24354 stopped out all 3 setups together.
   - Setups 4, 5, 6, 7, and 8 were simultaneously open between 11:26 and 12:37. At 12:37, NIFTY reached 24442.20, triggering targets on all 5 setups simultaneously.
2. **Impact of Single-Position Constraint (`SINGLE_ACTIVE_SEQUENCE`):**
   If an investor holds only a single active position at a time:
   - Setup 1 enters at 10:31 and stops out at 10:45 (-33.99 pts). Setups 2 and 3 would be **skipped**.
   - Setup 4 enters at 11:01 and reaches target at 12:37 (+73.10 pts). Setups 5, 6, 7, and 8 would be **skipped**.
   - Under `SINGLE_ACTIVE_SEQUENCE`: **2 trades total, 1 Win / 1 Loss, 50.0% Win Rate, Net +39.11 Points** (instead of 8 trades, 62.5% Win Rate, Net +280.84 Points).
3. **Simultaneous Stop/Target Collision Handling:**
   Enforces `ExitReason.SIMULTANEOUS_STOP_FIRST` (lines 945–950 of `spot_outcome_tracker.py`). If both the candle high touches target and low touches stop on the same 1m bar, it assumes the stop loss hit first.
4. **Gap-Through Stop Handling:**
   If the open gaps past the stop loss, `ExitReason.GAP_THROUGH_STOP` exits at `c_open`, accurately capturing full gap slippage.
5. **Cost & Friction Truthfulness:**
   - **P&L Type:** Gross underlying NIFTY spot index points.
   - **Friction:** Zero slippage (`default_slippage_points = 0.0`), zero brokerage, zero STT, zero exchange turnover fees.
   - **Nature of Results:** Pure forward paper simulations of an untradable index; not actual executed derivative contracts.

---

## 5. Remote-Access Security Regression Analysis

### 5.1 The Modification
In `backend/app/runtime/security.py`, lines 69–71:
```python
ALLOWED_REMOTE_ROUTE_METHODS: Dict[str, Set[str]] = {
    ...
    "/api/research/sessions": {"GET"},
    "/api/research/session": {"GET"},
    "/api/research/replay": {"POST"},
}
```

### 5.2 Security Impact Assessment
1. **Unauthenticated Remote Requests:**
   When an external request arrives from a remote Tailscale peer (e.g. `100.95.157.49`) without a valid session token, `authorize_request()` checks lines 2519–2527. It returns `401 Unauthorized` (`MISSING_TOKEN` / `INVALID_SESSION`). Unauthenticated callers cannot execute research replay.
2. **Authenticated Remote Sessions:**
   Because these routes were placed in `ALLOWED_REMOTE_ROUTE_METHODS`, any authenticated remote Office Mac session is authorized to call `GET /api/research/sessions`, `GET /api/research/session`, and execute CPU-intensive replays via `POST /api/research/replay`.
3. **Violation of Milestone P1 Scope:**
   Milestone P1 explicitly mandated a complete pause on remote access exposure:
   > *"Pause all remote-access provisioning work... The objective is to deliver visible, functional value to the user."*
   Exposing `/api/research/*` to remote callers creates an unnecessary attack surface and potential denial-of-service vector (expensive repeated replay loops) on the Home Mac.

### 5.3 Recommendation
Remove `/api/research/sessions`, `/api/research/session`, and `/api/research/replay` from `ALLOWED_REMOTE_ROUTE_METHODS`. Because local dashboard access uses loopback (`127.0.0.1`), loopback requests bypass this allowlist and remain fully authorized.

---

## 6. Product Usability Acceptance

### 6.1 Usability Findings
1. **Session Selection:** Functional. Populates dynamically from `GET /api/research/sessions`.
2. **Replay Execution:** Fast (execution time ~1.5s per session), deterministic, lookahead-free.
3. **Fail-Closed Verification:** On `2026-11-02`, 15 candidate bars were evaluated and correctly vetoed by Gatekeeper (0 qualified setups, 15 vetoed). Gate reasons (`GATE_5_UNFAVORABLE_RISK_REWARD`, `GATE_7_INVALID_STRUCTURAL_LEVELS`) match the raw scoring service.
4. **8-Gate Inspection Modal:** Clicking setup cards or chart pins displays the full 8-gate audit breakdown.
5. **No Mock Data:** The research workbench uses zero hardcoded mock statistics. All numbers derive directly from historical candles and Phase 2C gate outputs.

### 6.2 Identified Product Blockers & Usability Gaps
1. **Misleading Win Rate & Cumulative P&L:** Without an overlapping signal toggle, summing 5 simultaneous winning setups overstates strategy profitability (+280.84 pts vs +39.11 pts under a single-position model).
2. **Missing Feed Cutoff Notice:** The UI does not warn the user that the session ends prematurely at 15:15 IST due to broker truncation.
3. **Missing Gross Spot Point Disclaimer:** Users might mistake spot index points for actual options or futures cash profits.

---

## 7. Prioritized Remediation Roadmap

| Priority | Area | Required Action |
|---|---|---|
| **P1** | **Security** | Remove `/api/research/*` from `ALLOWED_REMOTE_ROUTE_METHODS` in `backend/app/runtime/security.py` to restore fail-closed remote isolation. |
| **P2** | **Backtest Engine** | Add a user-selectable `overlapping_policy` parameter (`INDEPENDENT_SIGNAL_EVENTS` vs `SINGLE_ACTIVE_SEQUENCE`) in `HistoricalResearchService` and UI to allow realistic single-position testing. |
| **P3** | **Data Transparency** | Add an explicit banner on the research dashboard stating: *"Dataset truncated at 15:15 IST by broker feed. Final 15m closing session and settlement VWAP unverified."* |
| **P4** | **Financial Labeling** | Clearly label attribution P&L as *"Gross Underlying Index Points (Zero Friction, Non-Tradable Cash Spot)"*. |

---

## 8. Audit Conclusion

Milestone P1 delivers genuine, functioning analytical value with impeccable lookahead-free mathematical guarantees. However, due to the premature addition of research routes to remote allowlists and the lack of overlapping trade disclosures, Milestone P1 cannot be accepted unconditionally. Upon completing the 4 prioritized remediations above, the product will meet the highest standards of financial integrity and local security.
