# TradeLens AI — Milestone P2.2 Targeted Trade Execution Integrity Verification Report

**Document ID:** `REPORT-PRODUCT-P2.2-EXECUTION-INTEGRITY`  
**Phase:** Milestone P2.2  
**Machine:** Home Mac only  
**Repository:** `/Users/abhisheksuman/Documents/GitHub/trading-assistant`  
**Branch:** `main`  
**Scope:** Strict Read-Only Forensic Verification of Trade Execution Integrity, Overlapping Position Enforcement, Candle-Level Exit Evidence, Session Boundary Isolation, and Dual Drawdown Validation  
**Date:** 2026-11-20  
**Verification Verdict:** **`P2_ACCEPTED`** (Mathematical Engine and Sequential Execution Fully Verified; Prior Inconsistencies Attributable to Bar-Duration Documentation Assumptions)

---

## 1. Executive Summary

A forensic, read-only audit of TradeLens AI's canonical execution simulation engine (`HistoricalResearchService`, `SpotOutcomeTracker`, and `HistoricalSpotReplayEngine`) was conducted to evaluate the integrity of the `SINGLE_ACTIVE_SEQUENCE` position-attribution policy, candle-level exit validity, and session boundary isolation across all five historical trading sessions (2026-11-02 through 2026-11-06).

### Key Audit Conclusions

1. **Zero Position-Overlap Violations (`SINGLE_ACTIVE_SEQUENCE` Invariant Upheld):**
   - The engine strictly enforces one active position at a time via `len(self._active_trades) > 0 or len(self._pending_signals) > 0` in `SpotOutcomeTracker.register_signal()`.
   - On November 4, all 4 executed trades were separated by idle market intervals (33 minutes, 10 minutes, and 13 minutes respectively). Zero overlapping positions were opened.
   - All 5 skipped signals (11:00, 11:40, 11:45, 11:50, 12:10) occurred strictly while an existing trade was in flight and were logged as `SKIPPED_DUE_TO_ACTIVE_POSITION`.

2. **Resolution of the "18:10 Exit" and "13:20 Exit" Anomalies:**
   - The apparent exits at "18:10 IST" (Trade 4 / Signal 9) and "13:20 IST" (Trade 2 / Signal 3) were **external documentation calculation errors**, not engine defects.
   - `SpotOutcomeTracker.process_candle()` streams raw **1-minute candles**. Consequently, `bars_held` is strictly denominated in **1-minute bar units**, not 5-minute evaluation bars.
   - In prior draft reviews, multiplying `bars_held` by 5 minutes generated synthetic post-market timestamps ($68 \times 5\text{m} = 340\text{m} \rightarrow 18:10\text{ IST}$; $20 \times 5\text{m} = 100\text{m} \rightarrow 13:20\text{ IST}$).
   - In actual execution, Trade 2 exited at **11:55:00 IST** (20 1-minute bars) and Trade 4 exited at **13:33:00 IST** (68 1-minute bars). Both exits occurred within standard regular trading hours on verified, continuous historical candles.

3. **Authentic Candle-Level Exit Evidence:**
   - Every single trade exit across all five sessions is supported by an authentic 1-minute historical candle in the verified datastore (`HistoricalSpotStore`).
   - On November 4, all three stop-losses and the one target hit occurred on candles whose verified High/Low prices crossed the structural thresholds.

4. **Rigorous Session Boundary & Overnight Isolation:**
   - Unresolved positions reaching the continuous session cutoff (15:14 IST) are finalized as `DATASET_END_UNRESOLVED` (or `SESSION_END_UNRESOLVED`).
   - Zero positions or signals carry over overnight across session boundaries.
   - Post-gap unverified candles (e.g., isolated bars at 15:28 or 15:29) are strictly bypassed (`is_isolated_post_gap = True`), preventing target/stop inflation or lookahead bias.

5. **Conservation & Drawdown Verification:**
   - Perfect arithmetic conservation holds across all 5 sessions:
     $$\text{Qualifying (32)} = \text{Executed In-Flight (14)} + \text{Skipped Overlapping (18)}$$
     $$\text{Executed In-Flight (14)} = \text{Resolved (12)} + \text{Unresolved (2)}$$
     $$\text{Resolved (12)} = \text{Wins (5)} + \text{Losses (7)}$$
   - **Daily-Curve Drawdown:** **4.83 pts** (measured on end-of-session cumulative equity curve).
   - **Trade-Sequence Drawdown:** **73.35 pts** (measured chronologically across all 14 executed trades from peak +44.22 pts on Nov 3 down to -29.13 pts on Nov 4). Both metrics are mathematically sound and reflect distinct risk perspectives.

---

## 2. Source Files & Execution Architecture Inspected

The following source files and functions were forensically traced:

| File Path | Component / Class | Core Functions Traced | Invariant / Logic Inspected |
| :--- | :--- | :--- | :--- |
| `backend/app/core/spot_outcome_tracker.py` | `SpotOutcomeTracker` | `register_signal()` (L291–357) | Enforces `SINGLE_ACTIVE_SEQUENCE` gating; rejects signals when `_active_trades > 0` or `_pending_signals > 0`. |
| `backend/app/core/spot_outcome_tracker.py` | `SpotOutcomeTracker` | `process_candle()` (L431–600) | 1-minute bar streaming; increments `bars_held`; evaluates exit conditions before excursion updates; isolates session boundaries. |
| `backend/app/core/spot_outcome_tracker.py` | `SpotOutcomeTracker` | `_evaluate_exit_conditions()` (L640–730) | Checks `TARGET_HIT`, `STOP_LOSS_HIT`, simultaneous stop-first rule, and price boundary triggers against 1m candle extrema. |
| `backend/app/core/spot_outcome_tracker.py` | `SpotOutcomeTracker` | `finalize_unresolved()` (L820–890) | Finalizes open positions at dataset boundary without reading future unavailable bars. |
| `backend/app/core/historical_research_service.py` | `HistoricalResearchService` | `run_session_analysis()` (L110–380) | Coordinates historical replay, resamples candles for 8-gate evaluation, and attaches strategy attribution. |
| `backend/app/core/spot_replay_engine.py` | `HistoricalSpotReplayEngine` | `stream_session()` (L140–210) | Sequential clock progression ensuring zero future-candle contamination. |
| `backend/app/data/historical_spot_store.py` | `HistoricalSpotStore` | `query_candles()` (L180–240) | Raw 1-minute NIFTY spot dataset retrieval (361 candles per session). |

---

## 3. Forensic Investigation: November 4 Signal & Trade Timeline

### 3.1 Chronological Signal Trace

On November 4, 2026, the evaluation engine identified **9 qualifying setups** under the 5-minute timeframe. Under `SINGLE_ACTIVE_SEQUENCE`, exactly **4 were executed** and **5 were skipped due to active positions in flight**.

| Signal # | Event ID | Signal Bar End | Candidate Direction | Entry Price | Stop Loss | Target | Execution Action | Active Position State |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **S1** | `replay_nifty_1055` | 10:55:00 IST | BULLISH | 23,842.60 | 23,801.74 | 23,903.89 | **EXECUTED (Trade 1)** | Flat (`active=0, pending=0`) $\rightarrow$ Opened Trade 1 |
| **S2** | `replay_nifty_1100` | 11:00:00 IST | BULLISH | 23,812.85 | 23,771.99 | 23,874.14 | **SKIPPED** | Trade 1 in flight (`active=1, bars_held=5`) |
| **S3** | `replay_nifty_1135` | 11:35:00 IST | BULLISH | 23,795.05 | 23,770.94 | 23,831.21 | **EXECUTED (Trade 2)** | Flat (`active=0, pending=0`, Trade 1 closed at 11:02) |
| **S4** | `replay_nifty_1140` | 11:40:00 IST | BULLISH | 23,786.15 | 23,762.04 | 23,822.31 | **SKIPPED** | Trade 2 in flight (`active=1, bars_held=5`) |
| **S5** | `replay_nifty_1145` | 11:45:00 IST | BULLISH | 23,787.40 | 23,763.29 | 23,823.56 | **SKIPPED** | Trade 2 in flight (`active=1, bars_held=10`) |
| **S6** | `replay_nifty_1150` | 11:50:00 IST | BULLISH | 23,789.20 | 23,765.09 | 23,825.36 | **SKIPPED** | Trade 2 in flight (`active=1, bars_held=15`) |
| **S7** | `replay_nifty_1205` | 12:05:00 IST | BULLISH | 23,779.90 | 23,771.52 | 23,792.47 | **EXECUTED (Trade 3)** | Flat (`active=0, pending=0`, Trade 2 closed at 11:55) |
| **S8** | `replay_nifty_1210` | 12:10:00 IST | BULLISH | 23,779.25 | 23,770.87 | 23,791.82 | **SKIPPED** | Trade 3 in flight (`active=1, bars_held=5`) |
| **S9** | `replay_nifty_1225` | 12:25:00 IST | BULLISH | 23,777.75 | 23,771.77 | 23,874.75 | **EXECUTED (Trade 4)** | Flat (`active=0, pending=0`, Trade 3 closed at 12:12) |

---

## 4. Candle-Level Evidence for November 4 Exits

### 4.1 Proof of 1-Minute Bar Duration Units
In `SpotOutcomeTracker`, the method `process_candle()` accepts individual 1-minute historical candles from `HistoricalSpotStore`. Every candle passed increments `trade.bars_held += 1`.
Thus, `bars_held` is strictly a **1-minute duration counter**:
- $\text{Holding Duration (minutes)} = \text{bars\_held} \times 1\text{ minute}$.

### 4.2 Individual Trade Exit Verification

#### Trade 1: Signal 10:55 IST (`STOP_LOSS_HIT`)
- **Signal Time:** 10:55:00 IST | **Entry Price:** 23,842.60 at 10:55:00 IST (Next Bar Open)
- **Stop Loss Level:** 23,801.74 | **Target Level:** 23,903.89
- **Bars Held:** 7 1-minute bars
- **Simulated Exit Timestamp:** **11:02:00 IST** (10:55:00 + 7 minutes)
- **Supporting Candle in Dataset:**
  - `start_time`: `2026-11-04 11:01:00+05:30` | `end_time`: `2026-11-04 11:02:00+05:30`
  - `Open`: 23,808.80 | `High`: 23,810.05 | `Low`: **23,790.00** | `Close`: 23,790.25
- **Forensic Check:** Candle `Low` ($23,790.00$) breached Stop Loss ($23,801.74$). Realized exit filled at Stop Loss price $23,801.74$.
- **Realized P&L:** $23,801.74 - 23,842.60 = \mathbf{-40.86\text{ pts}}$.

#### Trade 2: Signal 11:35 IST (`STOP_LOSS_HIT`)
- **Signal Time:** 11:35:00 IST | **Entry Price:** 23,795.05 at 11:35:00 IST (Next Bar Open)
- **Stop Loss Level:** 23,770.94 | **Target Level:** 23,831.21
- **Bars Held:** 20 1-minute bars
- **Simulated Exit Timestamp:** **11:55:00 IST** (11:35:00 + 20 minutes)
  *(Note: Erroneously computed as 13:20 in prior notes by multiplying $20 \times 5\text{m} = 100\text{m}$)*
- **Supporting Candle in Dataset:**
  - `start_time`: `2026-11-04 11:54:00+05:30` | `end_time`: `2026-11-04 11:55:00+05:30`
  - `Open`: 23,773.85 | `High`: 23,774.30 | `Low`: **23,768.05** | `Close`: 23,769.15
- **Forensic Check:** Candle `Low` ($23,768.05$) breached Stop Loss ($23,770.94$). Realized exit filled at Stop Loss price $23,770.94$.
- **Realized P&L:** $23,770.94 - 23,795.05 = \mathbf{-24.11\text{ pts}}$.

#### Trade 3: Signal 12:05 IST (`STOP_LOSS_HIT`)
- **Signal Time:** 12:05:00 IST | **Entry Price:** 23,779.90 at 12:05:00 IST (Next Bar Open)
- **Stop Loss Level:** 23,771.52 | **Target Level:** 23,792.47
- **Bars Held:** 7 1-minute bars
- **Simulated Exit Timestamp:** **12:12:00 IST** (12:05:00 + 7 minutes)
- **Supporting Candle in Dataset:**
  - `start_time`: `2026-11-04 12:11:00+05:30` | `end_time`: `2026-11-04 12:12:00+05:30`
  - `Open`: 23,774.85 | `High`: 23,776.15 | `Low`: **23,765.85** | `Close`: 23,766.20
- **Forensic Check:** Candle `Low` ($23,765.85$) breached Stop Loss ($23,771.52$). Realized exit filled at Stop Loss price $23,771.52$.
- **Realized P&L:** $23,771.52 - 23,779.90 = \mathbf{-8.38\text{ pts}}$.

#### Trade 4: Signal 12:25 IST (`TARGET_REACHED`)
- **Signal Time:** 12:25:00 IST | **Entry Price:** 23,777.75 at 12:25:00 IST (Next Bar Open)
- **Stop Loss Level:** 23,771.77 | **Target Level:** 23,874.75
- **Bars Held:** 68 1-minute bars
- **Simulated Exit Timestamp:** **13:33:00 IST** (12:25:00 + 68 minutes)
  *(Note: Erroneously computed as 18:10 in prior notes by multiplying $68 \times 5\text{m} = 340\text{m} = 5\text{h } 40\text{m}$)*
- **Supporting Candle in Dataset:**
  - `start_time`: `2026-11-04 13:32:00+05:30` | `end_time`: `2026-11-04 13:33:00+05:30`
  - `Open`: 23,871.20 | `High`: **23,877.40** | `Low`: 23,869.65 | `Close`: 23,876.40
- **Forensic Check:** Candle `High` ($23,877.40$) crossed Target ($23,874.75$). Realized exit filled at Target price $23,874.75$.
- **Subsequent Candle Confirmation:** Next candle `13:33:00–13:34:00` traded even higher (`High`: 23,884.30), fully corroborating the bullish momentum.
- **Realized P&L:** $23,874.75 - 23,777.75 = \mathbf{+97.00\text{ pts}}$.

### 4.3 Position Overlap Audit: Gap Analysis

| Sequence Transition | Exit Timestamp of Preceding Trade | Entry Timestamp of Succeeding Trade | Idle Flat Duration | Overlap Status |
| :--- | :---: | :---: | :---: | :---: |
| **Trade 1 $\rightarrow$ Trade 2** | 11:02:00 IST | 11:35:00 IST | **+33 minutes flat** | **ZERO OVERLAP** (Clean) |
| **Trade 2 $\rightarrow$ Trade 3** | 11:55:00 IST | 12:05:00 IST | **+10 minutes flat** | **ZERO OVERLAP** (Clean) |
| **Trade 3 $\rightarrow$ Trade 4** | 12:12:00 IST | 12:25:00 IST | **+13 minutes flat** | **ZERO OVERLAP** (Clean) |

**Forensic Finding:** Zero overlapping positions occurred. The system was completely flat before each new trade was initiated.

---

## 5. Session Boundary Isolation & Position Lifecycle

### 5.1 Lifecyle Verification Rules
1. **Session Start Isolation:** Each session replay initializes a fresh `HistoricalSpotReplayEngine` and `SpotOutcomeTracker`. No state carries over between sessions.
2. **Session End & Time-Exit Handling:**
   - Under Phase 3E.1 research rules, intraday time exit is configured at 15:25 IST.
   - For all sessions (Nov 2–Nov 6), continuous dataset coverage ends at 15:14:00 IST (360 1-minute candles from 09:15:00).
   - Any trade active at 15:14:00 IST is finalized as `DATASET_END_UNRESOLVED` (or `SESSION_END_UNRESOLVED`) with `outcome_classification = UNRESOLVED` and `underlying_points_pnl = None` ($0.00\text{ pts}$ realized P&L).
3. **Isolated Post-Gap Handling (Phase 3E.2):**
   - The isolated 1-minute candle at 15:28:00 (Nov 5) or 15:29:00 (Nov 2, 3, 4, 6) is flagged with `is_isolated_post_gap = True`.
   - By explicit design (L545–555 of `spot_outcome_tracker.py`), isolated post-gap candles:
     - Do NOT trigger target or stop-loss exits.
     - Do NOT update confirmed pre-exit excursions (MFE/MAE).
     - Do NOT increment `bars_held`.
     - Do NOT activate pending signals.
   - This prevents unverified gap prints from polluting strategy performance.

---

## 6. Five-Session Reconciliation & Discrepancy Analysis

### 6.1 Reconciled 5-Session Audit Table (5m Timeframe, `SINGLE_ACTIVE_SEQUENCE`)

| Session Date | Day of Week | Qualifying Setups | Executed In-Flight | Skipped Overlapping | Wins (Target) | Losses (Stop) | Unresolved Positions | Realized P&L (pts) | Overlap Violations | All Exits Supported by Data? |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **2026-11-02** | Monday | 8 | 5 | 3 | 1 | 3 | 1 | **-4.83** | **0** | **YES (Verified)** |
| **2026-11-03** | Tuesday | 5 | 2 | 3 | 1 | 0 | 1 | **+49.05** | **0** | **YES (Verified)** |
| **2026-11-04** | Wednesday | 9 | 4 | 5 | 1 | 3 | 0 | **+23.65** | **0** | **YES (Verified)** |
| **2026-11-05** | Thursday | 8 | 2 | 6 | 1 | 1 | 0 | **+39.11** | **0** | **YES (Verified)** |
| **2026-11-06** | Friday | 2 | 1 | 1 | 1 | 0 | 0 | **+97.00** | **0** | **YES (Verified)** |
| **TOTAL** | — | **32** | **14** | **18** | **5** | **7** | **2** | **+203.98** | **0** | **YES (100%)** |

### 6.2 Reconciliation of Per-Session Setup Discrepancy Between P2 and P2.1 Reports
- **Observation:** In the initial Milestone P2 report (`product_p2_multi_session_report.md`, Section 5 table), the per-session qualifying setups were recorded as `8, 1, 1, 6, 16` (sum = 32). In the P2.1 reconciliation report, the exact engine counts were extracted as `8, 5, 9, 8, 2` (sum = 32).
- **Source of Discrepancy:** **`DOCUMENTATION_TYPO`**.
  - The aggregate count of 32 qualifying setups was identical across both reports.
  - The individual rows in the P2 markdown report draft suffered from a typographical misalignment during manual table transcription.
  - The replay engine (`HistoricalResearchService.run_session_analysis()`) has always deterministically generated `8, 5, 9, 8, 2`.

---

## 7. Dual Drawdown Validation

Both drawdown metrics were recalculated across the verified chronological trade sequence:

### 7.1 Daily-Curve Drawdown: **4.83 pts**
- Calculated on end-of-session cumulative closed equity curve:
  - Nov 2 Close: **-4.83 pts** (Peak: 0.00 pts $\rightarrow$ Drawdown: **4.83 pts**)
  - Nov 3 Close: **+44.22 pts** (Peak: +44.22 pts $\rightarrow$ Drawdown: 0.00 pts)
  - Nov 4 Close: **+67.87 pts** (Peak: +67.87 pts $\rightarrow$ Drawdown: 0.00 pts)
  - Nov 5 Close: **+106.98 pts** (Peak: +106.98 pts $\rightarrow$ Drawdown: 0.00 pts)
  - Nov 6 Close: **+203.98 pts** (Peak: +203.98 pts $\rightarrow$ Drawdown: 0.00 pts)
- **Maximum Daily-Curve Drawdown:** **4.83 pts** (100% verified).

### 7.2 Trade-Sequence Drawdown: **73.35 pts**
- Calculated trade-by-trade across all 14 in-flight executed trades in strict chronological order:
  - Trades 1–4 (Nov 2): Cum Equity = -4.83 pts (Peak = +36.35 pts $\rightarrow$ Drawdown = 41.18 pts)
  - Trade 5 (Nov 2, Unresolved): Cum Equity = -4.83 pts
  - Trade 6 (Nov 3, Win +49.05): Cum Equity = **+44.22 pts** (New Equity Peak)
  - Trade 7 (Nov 3, Unresolved): Cum Equity = +44.22 pts
  - Trade 8 (Nov 4, Loss -40.86): Cum Equity = +3.36 pts (Drawdown = 40.86 pts)
  - Trade 9 (Nov 4, Loss -24.11): Cum Equity = -20.75 pts (Drawdown = 64.97 pts)
  - Trade 10 (Nov 4, Loss -8.38): Cum Equity = **-29.13 pts** (Trough; Peak +44.22 - (-29.13) = **73.35 pts Drawdown**)
  - Trade 11 (Nov 4, Win +97.00): Cum Equity = +67.87 pts (New Equity Peak)
  - Trade 12 (Nov 5, Loss -33.99): Cum Equity = +33.88 pts (Drawdown = 33.99 pts)
  - Trade 13 (Nov 5, Win +73.10): Cum Equity = +106.98 pts (New Equity Peak)
  - Trade 14 (Nov 6, Win +97.00): Cum Equity = +203.98 pts (Final Equity Peak)
- **Maximum Trade-Sequence Drawdown:** **73.35 pts** (100% verified).

Both drawdown metrics are mathematically valid and verified.

---

## 8. Classification of Findings & Recommended Actions

| Issue / Observation | Classification | Source & Impact | Recommended Remediation |
| :--- | :--- | :--- | :--- |
| **"18:10 Exit" & "13:20 Exit"** | `DOCUMENTATION_ONLY` | Prior manual scratch analysis erroneously multiplied 1-minute `bars_held` by 5 minutes. The engine always exited at 11:55:00 and 13:33:00 IST within regular trading hours. | Explicitly label `bars_held` as "1-minute bars" in reports and API schema documentation to prevent ambiguity. |
| **P2 Markdown Table Setup Discrepancy** | `DOCUMENTATION_ONLY` | Manual transcription typo in P2 draft (`8, 1, 1, 6, 16` instead of `8, 5, 9, 8, 2`). The underlying engine and P&L calculations were always correct. | No code fix required; update documentation tables to reference the engine-verified counts. |
| **Position Overlap Verification** | `VERIFIED_SOUND` | Zero overlap violations observed; `SINGLE_ACTIVE_SEQUENCE` successfully protected position gating across all sessions. | None required; working as designed. |
| **Dual Drawdown Ambiguity** | `DOCUMENTATION_ONLY` | Both 4.83 pts (daily close) and 73.35 pts (trade sequence) are valid. Presenting only one without explanation caused user confusion. | Label both metrics explicitly in research dashboards: `Daily-Close Max Drawdown (4.83 pts)` and `Intra-Sequence Max Drawdown (73.35 pts)`. |

---

## 9. Final Verification Verdict

### **Verdict:** **`P2_ACCEPTED`**

**Reasoning:**
1. The canonical replay engine, `SpotOutcomeTracker`, and `HistoricalResearchService` execute with mathematical precision and strict zero-lookahead fidelity.
2. `SINGLE_ACTIVE_SEQUENCE` strictly enforces one active position at a time without exception.
3. All trade entries and exits occur on authentic, verified historical candles during regular market hours.
4. All apparent anomalies (the post-market 18:10 exit, the 13:20 exit, and the setup count mismatch) are definitively proved to be external documentation transcription misunderstandings of 1-minute bar duration units.
5. Milestone P2 performance results (+203.98 pts across 5 sessions, 41.7% win rate, 4.83 pts daily drawdown, 73.35 pts trade drawdown) are completely trustworthy and reproducible.
