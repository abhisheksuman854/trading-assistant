# TradeLens AI — Recommendation Accuracy Validation: Phase 1 Baseline Audit

- **Audit Date:** 2026-12-11
- **Workspace:** `/Users/abhisheksuman/Documents/GitHub/tradelens-ai` (`branch: main`)
- **Mode:** Strictly Read-Only Baseline Audit (no broker login, no order execution, no data fabrication, no code/scoring/dataset/git modifications)
- **Final Verdict:** **`HISTORICAL_DATA_REQUIRED`**

---

## 1. Executive Summary

TradeLens AI already has a **lookahead-free NIFTY Spot replay and outcome-attribution pipeline** (`HistoricalSpotReplayEngine` + `SpotOutcomeTracker` + `SpotOutcomeAttributor`) backed by 70 passing replay/outcome/store unit tests. However, **a genuine, statistically meaningful market prediction accuracy evaluation cannot run today**:

1. **Insufficient NIFTY Historical Data:** Only **5 trading days** (`2026-11-02` to `2026-11-06`, `1,805` 1-minute candles) are stored locally, and each day truncates at `15:14 IST` (with 1 isolated post-gap candle at `15:28`/`15:29`). Running the canonical 5m replay (`SINGLE_ACTIVE_SEQUENCE`, `NEXT_BAR_OPEN`) over all 1,805 candles produces **only 1 accepted directional NIFTY recommendation** (`1` `BULLISH` target hit for `+67.6` pts, `0` `BEARISH`, plus `31` `NEUTRAL` gate-passing no-trade evaluations and `13` rejected counterfactuals).
2. **Zero Stock Historical Data & Replay Pipeline:** Individual stock recommendations (`shortlist_engine.py`) have **zero** stored historical OHLCV, fundamental snapshot, or option-chain data on disk, and **no** historical replay or outcome-tracking engine analogous to `HistoricalSpotReplayEngine`.
3. **Zero Persisted Live Recommendations:** No live or historical recommendation events (`SpotReplayEvent` or stock shortlist snapshots) are persisted to disk (`backend/app/data/ledger_store.json` is only a 19-record manual/sample trade journal).

---

## 2. Current Recommendation Capabilities

TradeLens AI has two separate recommendation pipelines in `backend/app/core/`:

### A. NIFTY Spot Multi-Timeframe Setup Pipeline (`setup_scoring.py`)
- **Entrypoint & Functions:**
  - `SetupScoringService.evaluate_opportunity()` (`backend/app/core/setup_scoring.py:1781`)
  - `score_directional_confluence()` (`setup_scoring.py:233`)
  - `calculate_structural_trade_levels()` (`setup_scoring.py:1120`) and `calculate_structural_target()` (`setup_scoring.py:979`)
  - `evaluate_canonical_eight_gates()` (`setup_scoring.py:1479`)
- **Supported Timeframes:** `15s` (`Timeframe.S15`, unavailable in historical spot replay), `1m` (`M1`), `3m` (`M3`), `5m` (`M5`), and `15m` (`M15`).
- **Direction Classifications:** `BULLISH`, `BEARISH`, `NEUTRAL` (both scores `< 60.0`), and `CONFLICTED` (both scores `>= 60.0`), yielding `trade_action` of `QUALIFIED_SETUP` (only when `BULLISH`/`BEARISH` and all 8 gates pass) or `NO_TRADE`.
- **Trade Fields Produced:**
  - `entry_price` (latest closed 1m/5m close at signal time), `stop_loss_price` (nearest confirmed 5m/15m fractal pivot +/- `0.2 * ATR`), `target_price` (deterministic structural hierarchy), `risk_points`, `reward_points`, `risk_reward_ratio`, and option-premium R:R (`UNAVAILABLE` when `option_quote` is absent).
  - **Missing from `SetupScoringService` output:** Explicit `expected_holding_period` (handled instead as an intraday cutoff assumption `intraday_time_exit=15:25` or `max_holding_bars` in `SpotOutcomeTracker`) and a separate structural invalidation field distinct from `stop_loss_price`.
- **Canonical Eight Gates (`evaluate_canonical_eight_gates`):**
  1. `GATE_1_SQUEEZE_COMPRESSION`: Rejects `ACTIVE_COMPRESSION` on `15m`/`5m`.
  2. `GATE_2_CONFLICTING_MTF_REGIMES`: Rejects setups opposing `15m` macro trend regime.
  3. `GATE_3_HIGH_MUTUAL_CONFLUENCE`: Rejects `CONFLICTED` (`bull >= 60` and `bear >= 60`).
  4. `GATE_4_FEED_GAP_OR_UNRELIABLE_DATA`: Rejects `FEED_GAP` data quality degradation.
  5. `GATE_5_UNFAVORABLE_RISK_REWARD`: Rejects `risk_reward_ratio < MIN_RISK_REWARD`.
  6. `GATE_6_UNTRADABLE_OPTION_CONTRACT`: Validates option liquidity/spread/freshness if an `option_quote` is supplied.
  7. `GATE_7_INVALID_STRUCTURAL_LEVELS`: Rejects missing or inverted entry/stop/target geometry.
  8. `GATE_8_DEVELOPING_UNCONFIRMED_BAR`: Rejects signals if `setup_depends_on_developing_bar=True` or `is_candle_closed=False`.
- **Closed-Candle Enforcement:** `evaluate_opportunity(..., is_candle_closed=True, setup_depends_on_developing_bar=False)` queries closed candles (`include_developing=False`) and enforces Gate 8.
- **Persistence:** None. Live `/api/scan` (`backend/app/main.py:427`) and replay `SpotReplayEvent` records are ephemeral in memory unless written by an external caller.

### B. Individual Stock Shortlisting Pipeline (`shortlist_engine.py`)
- **Entrypoint & Functions:**
  - `evaluate_single_stock_full_profile()` (`backend/app/core/shortlist_engine.py:118`)
  - `scan_and_shortlist_universe()` (`shortlist_engine.py:329`), called by `TradeLensAppRuntime.get_scan_payload()` (`backend/app/main.py:430`)
  - `calculate_risk_reward()` (`shortlist_engine.py:14`)
  - `compute_setup_probability_metrics()` (`backend/app/core/probability.py:40`)
- **Supported Classifications & Timeframes:** `LONG` or `SHORT` direction; categorizes outputs as `SWING` or `INTRADAY` (`top_swing_setups`, `top_intraday_setups`, `top_options_setups`, `avoid_or_vetoed`), plus hard veto filters (earnings proximity `<= 2` days, overextension from 20 EMA, unavailable/low `< 1.4` R:R, fundamental distress `< 35`, volume trap `RVOL < 0.7`).
- **Trade Fields Produced:** `entry_range`, `stop_loss`, `target_1`, `target_2`, `invalidation_level` (set equal to `stop_loss`), `risk_per_share`, `risk_reward_ratio`, and `probability` (`confluence_score` marked `UNVALIDATED_RULE_ESTIMATE` when `historical_dataset_stats` is not supplied). No `expected_holding_period` field is emitted.
- **Closed-Candle & Replay Gap:** `evaluate_single_stock_full_profile()` takes a pre-built snapshot `stock_record` (`candles`, `fundamentals`, `option_chain`); it has **no** historical replay loop, **no** `LookaheadFreeCandleAccess`, and **no** outcome tracker.

---

## 3. Actual Historical Data Inventory

Read-only inspection of `data/` and `data/historical/spot/NIFTY/manifests/manifest_nifty_69ca9b77.json`:

| Item | Observed State |
|---|---|
| **Instruments Covered** | **`NIFTY` spot index only.** Zero individual stocks, zero futures, zero option chains. |
| **Date Range** | `2026-11-02T09:15:00+05:30` to `2026-11-06T15:30:00+05:30` (**5 trading sessions**: Nov 2–Nov 6, 2026). |
| **Candle Interval** | `1m` (1-minute bars). |
| **Record Count** | **1,805** CSV rows (`361` per session) in `data/historical/spot/NIFTY/year=2026/month=11/candles_NIFTY_2026_11.csv` (`341,381` bytes), all `is_closed=True`, `data_status=HISTORICAL`, `volume_semantics=NOT_APPLICABLE`. |
| **Duplicates / Conflicts** | `0` duplicate timestamps, `0` exact duplicates, `0` conflicting duplicates, `0` invalid OHLC rows. |
| **Missing Intervals & Gaps** | **5 missing intraday intervals** (`15:15:00`–`15:29:00` on Nov 2, 3, 4, 6 [14 candles each]; `15:15:00`–`15:28:00` on Nov 5 [13 candles]), attributed in the manifest to `BROKER_HISTORICAL_FEED_INTRADAY_TRUNCATION`. Each session has 1 `ISOLATED_POST_GAP_UNVERIFIED` candle (`15:29` or `15:28`). |
| **Provenance & Authenticity** | **Genuine market data** acquired via `ANGEL_ONE` (`ANGEL_ONE_historical`, retrieval `2026-11-10T17:26:24+05:30`, checkpoint `data/checkpoints/checkpoint_nifty_2026-11-02_2026-11-06.json`, raw sha256 `9c7008c81e2045e6fc52fc5a197cf9891d30e45d38d9f342b03a013365fa0065`). Note: `backend/app/data/ledger_store.json` (19 trades) and `scratch/sample_*.json` are sample/journal artifacts, not historical market data. |

---

## 4. Existing Replay & Signal Evidence

### Replay Architecture & Anti-Leakage Safeguards (`spot_replay_engine.py`, `market_structure.py`, `spot_outcome_tracker.py`)
1. **Closed-Candle-Only & Monotonic Clock:** `HistoricalSpotReplayEngine.run_replay()` advances `ReplayClock` monotonically to `candle.end_time` (`spot_replay_engine.py:435-442`). `LookaheadFreeCandleAccess.get_closed_candles()` (`L190-214`) filters strictly by `end_time <= curr_t`, raises `LookaheadViolationError` on future writes (`L175-179`), and returns `[]` for `15s` (`L201-203`).
2. **Multi-Timeframe Alignment Without Future Candles:** `MTFReplaySynchronizer.process_one_minute_candle()` (`L270`) emits `3m`, `5m`, and `15m` closed candles only upon full interval elapsed; `reset_session()` clears active buckets at day boundaries.
3. **Isolated Post-Gap Protection:** `run_replay()` (`L445-449`) and `SpotOutcomeTracker.process_candle()` exclude `ISOLATED_POST_GAP_UNVERIFIED` candles from resampling, indicators, scoring, signal activation, and exit/MFE/MAE updates.
4. **Pivot Confirmation:** `identify_fractal_pivots()` (`backend/app/core/market_structure.py:137-311`) confirms a pivot at bar `i` only after confirming bar `i + k` has `is_closed=True` and stamps `confirmation_timestamp` from the confirming bar's `end_time`.
5. **Conservative Execution:** `SpotOutcomeTracker` fills at `NEXT_BAR_OPEN` (candle `T+1`), invalidates opens beyond/equal to stop or target, applies `SIMULTANEOUS_STOP_FIRST` when both target and stop are touched in the same 1m bar, and marks terminal-candle excursions as `INTRABAR_SEQUENCE_UNKNOWN`.

### Live Read-Only Replay Output Observed Today (5-Day NIFTY Dataset)
Running `HistoricalSpotReplayEngine` + `SpotOutcomeTracker(overlapping_policy=SINGLE_ACTIVE_SEQUENCE, entry_convention=NEXT_BAR_OPEN)` on `data/historical` (`storage_format="csv"`, `evaluate_on_timeframe="5m"`):
- **Candles processed:** `1,805`
- **5m evaluation steps (`SpotReplayEvent`):** `360`
- **Events passing 8 gates (`canonical_eight_gates_status=True`):** `32` (`2026-11-02`: `8`, `2026-11-03`: `5`, `2026-11-04`: `9`, `2026-11-05`: `8`, `2026-11-06`: `2`)
- **Directional breakdown of those 32 events:** `NEUTRAL: 31`, **`BULLISH: 1`**, **`BEARISH: 0`**
- **Headline Accepted Directional Observations (`SpotOutcomeAttributor`):**
  - `total_observations`: **`1`** (`BULLISH: 1`, `BEARISH: 0`)
  - `resolved_observations`: **`1`** (`TARGET_REACHED: 1`, `STOP_LOSS_HIT: 0`, `UNRESOLVED: 0`)
  - `total_realized_points_pnl`: **`+67.6`** pts (`avg_confirmed_mfe_points: 67.6`, `avg_confirmed_mae_points: 10.4`, `avg_bars_held_resolved: 92.0`)
- **Rejected Counterfactuals:** `13` total (`6` eligible, `4` resolved target hits, `2` unresolved).
- **Important Observation:** Because `evaluate_canonical_eight_gates()` does not reject `NEUTRAL` (Gate 3 only rejects `bull >= 60 and bear >= 60`), 31 `NEUTRAL` (`NO_TRADE`) steps had `canonical_eight_gates_status=True`. Only 1 directional (`BULLISH`) setup occurred in the entire 5-day sample.

---

## 5. Existing Test Evidence

Executed read-only in this session (`PYTHONPATH=.:backend backend/.venv/bin/python3.12 -m unittest ... -v`):
- **`test_spot_replay_engine.py`, `test_spot_outcome_tracker.py`, `test_historical_coverage_audit.py`, `test_historical_spot_store.py`:** **70 tests ran in 0.281s — OK** (`0` failures, `0` errors, `0` skips).
- These unit/audit tests prove mechanical lookahead isolation, pivot confirmation timing, gap detection, duplicate quarantine, and denominator accounting—**not** statistical prediction accuracy on out-of-sample market data.

---

## 6. Missing Prerequisites

1. **Multi-Month Genuine NIFTY Historical Dataset:** 5 trading days (yielding 1 accepted directional NIFTY trade and 0 bearish trades) cannot measure win rate, expectancy, drawdown, or regime stability. At minimum, several months (e.g., 6–12+ months covering trending, range-bound, high/low-volatility regimes) of validated `1m` NIFTY spot data are required, ideally resolving or explicitly accounting for the `15:15–15:29` feed truncation.
2. **Individual Stock Historical Data Store & Replay/Outcome Engine:** No historical stock OHLCV/fundamental/option-chain store exists on disk, and `shortlist_engine.py` has no lookahead-free replay harness or `OutcomeTracker`.
3. **Explicit Transaction-Cost & Holding-Horizon Standardization:** `SpotOutcomeTracker` currently measures gross underlying spot points (`slippage_points` optional, no brokerage/STT/slippage deduction in `SpotOutcomeAttributor`, and no `expected_holding_period` on `SetupScoringService` outputs).
4. **Live Recommendation Persistence (for Forward Validation):** Neither `/api/scan` nor NIFTY setup evaluations persist timestamped recommendations to an immutable audit log for forward out-of-sample tracking.

---

## 7. Proposed Outcome Validation Methodology & Performance Metrics

### Per-Recommendation Record Schema (Separate NIFTY vs. Individual Stocks; Separate Long vs. Short and Each Timeframe)
For every closed-candle recommendation generated at bar close `T`:
- `signal_timestamp` (candle `T` close IST), `instrument`, `timeframe` (`1m`/`3m`/`5m`/`15m` for NIFTY; `INTRADAY`/`SWING` for stocks), `direction` (`BULLISH`/`LONG` vs. `BEARISH`/`SHORT`).
- `entry_price` & `entry_execution_assumption` (`NEXT_BAR_OPEN` at `T+1` open + configured slippage; never earlier than `T+1`).
- `stop_loss` & `target` (frozen from signal `T`; `ENTRY_INVALIDATED` / `MISSED_ENTRY` if `T+1` opens beyond stop/target; excluded fields marked `UNAVAILABLE` and never invented).
- `evaluation_horizon` (intraday session square-off cutoff for intraday setups; explicit `N`-bar / `N`-day horizon for swing setups).
- `exit_outcome`: `TARGET_REACHED` vs. `STOP_LOSS_HIT` vs. `TIME_EXIT` vs. `UNRESOLVED` (missing/ambiguous/gap-truncated data never counted as a win; conservative `SIMULTANEOUS_STOP_FIRST` if both touched in the same bar).
- `mfe_points` / `mae_points` (confirmed pre-exit bars only; terminal bar marked `INTRABAR_SEQUENCE_UNKNOWN`).
- `gross_outcome` (points / %) and `net_outcome` (gross minus round-trip slippage, brokerage, STT, exchange/SEBI/stamp charges).

### Required Performance Metrics (All Denominators Explicitly Declared; Confluence Score Never Treated as Win Probability)
- **Total valid recommendations:** Count of eligible executed signals (`N_eligible`), separate from `ENTRY_INVALIDATED`, `MISSED_ENTRY`, `EXCLUDED_NON_ELIGIBLE`, and rejected counterfactuals.
- **Correct directional predictions:** Count & % where favorable movement or terminal close aligned with predicted direction (reported separately from target hits).
- **Target hit rate:** `N_target / N_resolved` and `N_target / N_eligible`.
- **Stop-loss hit rate:** `N_stop / N_resolved` and `N_stop / N_eligible`.
- **Unresolved/expired rate:** `N_unresolved / N_eligible` and `N_time_exit / N_eligible`.
- **Win/Loss ratio:** `Avg_Win_Net / Avg_Loss_Net` (and count ratio `N_win / N_loss`).
- **Average Reward/Risk:** Mean planned `reward_points / risk_points` and realized `R`-multiple (`net_pnl / initial_risk`).
- **Net Expectancy:** `(P_win * Avg_Win_Net) - (P_loss * Avg_Loss_Net)` per resolved and per eligible trade.
- **Profit Factor:** `Sum(Net_Wins) / Sum(|Net_Losses|)`.
- **Maximum Drawdown:** Peak-to-trough decline across both chronological trade-sequence equity and daily-close equity.
- **Stratification:** Reported separately by **instrument** (`NIFTY` vs. individual stocks), **timeframe**, **direction** (`LONG` vs. `SHORT`), and **market regime** (`TRENDING_BULLISH`, `TRENDING_BEARISH`, `RANGE_BOUND`, `VOLATILITY_COMPRESSION`/`EXPANSION`).

---

## 8. Out-of-Sample Validation Assessment

- **Can current data support train/dev vs. untouched out-of-sample evaluation?** **No.** Five trading days (`1,805` bars, `1` accepted directional NIFTY signal, `0` stock signals) cannot be partitioned into a development set and an untouched out-of-sample test set without collapsing sample size to zero.
- **Statistical Validity:** Statistically meaningless at `n = 1` resolved NIFTY trade (`0` bearish trades, `0` stock trades). Any parameter tuning on this 5-day window would constitute severe overfitting.

---

## 9. Can a Genuine Accuracy Evaluation Run Today? & Exact Next Step

- **Can a genuine accuracy evaluation run today?** **No.** Mechanical replay and unit tests work (`70/70` pass), but the evidence base (`1` accepted NIFTY trade over 5 days; `0` stock historical data) is far too small to evaluate market prediction accuracy.
- **Exact Next Step Required:**
  1. On the **Home Mac** (with owner-authorized `.env` Angel One credentials), run `backend/app/scripts/acquire_historical_spot.py` to acquire and manifest-validate a **multi-month NIFTY 1m historical dataset** (e.g., 6–12 months), and partition it chronologically into a frozen development window and an untouched out-of-sample evaluation window.
  2. In parallel, decide/define historical OHLCV acquisition and a lookahead-free replay harness for **individual stocks** before making any accuracy claims for stock recommendations.

---

## 10. Final Verdict

**`HISTORICAL_DATA_REQUIRED`**
