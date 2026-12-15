# TradeLens AI — Milestone P2.3: Independent Backtest Realism & Performance Validation Report

**Document ID:** `REPORT-PRODUCT-P2.3-REALISM-VALIDATION`  
**Phase:** Milestone P2.3  
**Machine:** Home Mac only  
**Repository:** `/Users/abhisheksuman/Documents/GitHub/trading-assistant`  
**Branch:** `main`  
**Mode:** Strict Read-Only Forensic Investigation  
**Reference Baseline:** Milestone P2.2 Targeted Trade Execution Integrity Verification Report  
**Date:** 2026-11-30  

---

## 1. Executive Summary & Verification Taxonomy

Milestone P2.2 confirmed that the calculation engine, deterministic replay loop, and position-accounting invariants of TradeLens AI operate without internal arithmetic defects. Under `SINGLE_ACTIVE_SEQUENCE`, the engine produced **+203.98 underlying spot points** across five historical sessions (2026-11-02 to 2026-11-06), with 12 resolved trades, 2 unresolved positions, a 41.67% win rate, a 4.83-point daily-close drawdown, and a 73.35-point trade-sequence drawdown.

Milestone P2.3 conducted an independent forensic investigation into whether these results represent an **executable, realistic trading strategy**, or whether they reflect an idealized, untradable simulation.

### Final Verification Verdict Taxonomy

| Domain | Status | Forensic Assessment |
| :--- | :---: | :--- |
| **1. Engine Correctness** | **`VERIFIED`** | State transitions, clock synchronization, 1-minute candle streaming, and `SINGLE_ACTIVE_SEQUENCE` gating are mechanically and mathematically sound. |
| **2. Historical Simulation Fidelity** | **`VERIFIED`** | Sequential replay strictly reflects the underlying 1-minute historical dataset without forward lookahead or intrabar timing leaks. |
| **3. Execution-Price Realism** | **`THEORETICAL_IDEALIZED`** | Entry at next-bar open is realistic, but fills at exact off-tick price thresholds (e.g., 23,801.74), zero queue-priority modeling, zero slippage, and simulation on an untradable spot index represent an idealized abstraction. |
| **4. Net Profitability After Costs** | **`NOT_VERIFIED_IN_REAL_MARKETS`** | Gross +203.98 spot points drops to **+59.98 to +143.98 points** when mapped to NIFTY Futures with realistic statutory taxes (STT 0.02%), exchange fees, brokerage, and slippage. Sideways/choppy days (Nov 4) turn from net positive (+23.65 pts) to net negative (-10.35 pts). |
| **5. Strategy Robustness** | **`NOT_VERIFIED`** | Sample size ($N=12$ resolved trades over 5 days) is statistically negligible. All 5 sessions occurred during an explosive 1,808-point (+7.78%) one-way bull market. Zero bear market or sideways regimes exist in the dataset. 100% of signals were Bullish. |
| **6. Live-Trading Readiness** | **`NOT_READY`** | System lacks derivative execution mapping (Futures/Options basis & delta), order-type routing (SL-L/Limit), live fee schedules, and multi-regime empirical validation. Strictly limited to local research. |

---

## 2. Source-Level Execution Path & Price Fill Realism

### 2.1 Code Path Architecture
The execution pipeline was traced across `backend/app/core/spot_outcome_tracker.py` and `backend/app/core/historical_research_service.py`:

```
5m Closed Candle at T 
  └── HistoricalResearchService evaluates 8-gate setup
        └── If all gates pass: tracker.register_signal(event)
              └── If active/pending trade exists: SKIPPED_DUE_TO_ACTIVE_POSITION (recorded at T)
              └── Else: Signal queued in self._pending_signals (awaiting T+1 open)

1m Historical Candle at T+1 arrives via tracker.process_candle(candle):
  ├── STEP 1: Activate Pending Signals
  │     └── Validates geometry (c_open vs stop/target)
  │     └── Fills entry at candle.open (Next-Bar Open convention)
  │     └── Adds to self._active_trades
  └── STEP 2: Evaluate Active Trades (Exit Check FIRST)
        ├── Check Condition 1: Gap-Through Stop (c_open <= stop) -> fills at c_open
        ├── Check Condition 2: Simultaneous Touch (c_low <= stop and c_high >= target) -> STOP-FIRST
        ├── Check Condition 3: Normal Stop Loss (c_low <= stop) -> fills at exact stop
        ├── Check Condition 4: Target Reached (c_high >= target) -> fills at exact target
        └── Check Condition 5: Session Time Exit (c_end >= 15:25) -> fills at c_close
```

### 2.2 Entry Price Assumptions
* **Mechanism:** Fills strictly at `candle.open` of the first 1-minute candle following signal confirmation (`sig_time == candle.start_time`).
* **Empirical Verification:** Across all 14 executed trades, `entry_reference_price` matches the actual 1-minute historical candle open with **100.0% precision** ($\Delta = 0.00$).
* **Realism Evaluation:** Next-bar open execution is realistic for automated algorithmic systems executing at market or marketable limit upon bar close. However, zero slippage was applied in the default configuration (`default_slippage_points = 0.0`).

### 2.3 Exit Price Assumptions & Off-Tick Discretization
* **Target Fill Behavior:** When `c_high >= target`, the engine assigns `exit_price = target`.
* **Stop Fill Behavior:** When `c_low <= stop`, the engine assigns `exit_price = stop`.
* **Gap Behavior:** If `c_open <= stop` (adverse gap), it fills at the worse price (`c_open`). If `c_open >= target` (favorable gap), it fills at `target` (conservative: does not credit windfall gap profit).
* **Simultaneous Touch:** In `Condition 2` (L945–959), if both stop and target are breached within the same 1-minute bar, the engine triggers `SIMULTANEOUS_STOP_FIRST`, awarding zero target credit and full stop loss. (Forensic inspection confirmed zero simultaneous touches occurred across the 12 resolved trades).
* **Execution Realism Defects:**
  1. **Off-Tick Precision:** NIFTY derivatives trade at discrete **0.05 index point ticks**. The backtest logs fills at exact theoretical floats (e.g., Stop `23,801.74`, Target `23,874.75`). These prices do not exist in the exchange matching engine.
  2. **Zero Slippage on Stop-Loss Hits:** In reality, when an intraday stop trigger is hit, a market or stop-limit order suffers execution drag (market impact, order queue latency). In fast 1-minute bars with 15–20 point ranges, stop slippage of 1.0 to 3.0 points is standard.
  3. **Guaranteed Limit Fills at High:** On Nov 4 Trade 4, the Target was `23,874.75` and the 1-minute bar High was `23,877.40` (a margin of only 2.65 points). In live limit order books, touching a target by 2 points does not guarantee complete queue fills.

---

## 3. Independently Reconstructed Trade Ledger

Every executed trade was independently reconstructed from the raw 1-minute candle database (`HistoricalSpotStore`) and verified against the engine logs:

| # | Session | Direction | Signal Time | Entry Time | Entry Price | Stop Loss | Target Level | Exit Time | Exit Reason | Bars (1m) | Gross P&L (pts) | Exit Candle Range (O / H / L / C) |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **1** | 2026-11-02 | BULLISH | 10:20:00 | 10:20:00 | 23,294.35 | 23,285.92 | 23,330.70 | 10:27:00 | `TARGET_HIT` | 7 | **+36.35** | 23324.65 / 23335.50 / 23323.75 / 23331.35 |
| **2** | 2026-11-02 | BULLISH | 11:15:00 | 11:15:00 | 23,337.65 | 23,319.94 | 23,360.50 | 11:21:00 | `STOP_LOSS_HIT` | 6 | **-17.71** | 23329.20 / 23329.75 / 23317.35 / 23317.35 |
| **3** | 2026-11-02 | BULLISH | 12:45:00 | 12:45:00 | 23,293.40 | 23,277.84 | 23,352.55 | 12:55:00 | `STOP_LOSS_HIT` | 10 | **-15.56** | 23288.35 / 23288.35 / 23272.35 / 23272.40 |
| **4** | 2026-11-02 | BULLISH | 13:00:00 | 13:00:00 | 23,285.55 | 23,277.64 | 23,352.55 | 13:02:00 | `STOP_LOSS_HIT` | 2 | **-7.91** | 23282.90 / 23282.90 / 23272.95 / 23275.90 |
| **5** | 2026-11-02 | BULLISH | 13:35:00 | 13:35:00 | 23,230.45 | 23,205.64 | 23,352.55 | 15:15:00 | `DATASET_END` | 100 | **0.00** *(+99.90 MTM)* | 23325.80 / 23334.50 / 23321.05 / 23330.35 |
| **6** | 2026-11-03 | BULLISH | 12:25:00 | 12:25:00 | 23,656.15 | 23,623.45 | 23,705.20 | 13:17:00 | `TARGET_HIT` | 52 | **+49.05** | 23696.35 / 23718.15 / 23695.30 / 23712.15 |
| **7** | 2026-11-03 | BULLISH | 14:25:00 | 14:25:00 | 23,680.80 | 23,638.60 | 23,746.25 | 15:15:00 | `DATASET_END` | 50 | **0.00** *(+49.00 MTM)* | 23717.70 / 23736.45 / 23711.95 / 23729.80 |
| **8** | 2026-11-04 | BULLISH | 10:55:00 | 10:55:00 | 23,842.60 | 23,801.74 | 23,903.89 | 11:02:00 | `STOP_LOSS_HIT` | 7 | **-40.86** | 23808.80 / 23810.05 / 23790.00 / 23790.25 |
| **9** | 2026-11-04 | BULLISH | 11:35:00 | 11:35:00 | 23,795.05 | 23,770.94 | 23,831.21 | 11:55:00 | `STOP_LOSS_HIT` | 20 | **-24.11** | 23773.85 / 23774.30 / 23768.05 / 23769.15 |
| **10** | 2026-11-04 | BULLISH | 12:05:00 | 12:05:00 | 23,779.90 | 23,771.52 | 23,792.47 | 12:12:00 | `STOP_LOSS_HIT` | 7 | **-8.38** | 23774.85 / 23776.15 / 23765.85 / 23766.20 |
| **11** | 2026-11-04 | BULLISH | 12:25:00 | 12:25:00 | 23,777.75 | 23,771.77 | 23,874.75 | 13:33:00 | `TARGET_HIT` | 68 | **+97.00** | 23871.20 / 23877.40 / 23869.65 / 23876.40 |
| **12** | 2026-11-05 | BULLISH | 10:30:00 | 10:30:00 | 24,388.30 | 24,354.31 | 24,439.30 | 10:45:00 | `STOP_LOSS_HIT` | 15 | **-33.99** | 24359.50 / 24361.25 / 24344.90 / 24348.45 |
| **13** | 2026-11-05 | BULLISH | 11:00:00 | 11:00:00 | 24,369.10 | 24,320.37 | 24,442.20 | 12:37:00 | `TARGET_HIT` | 97 | **+73.10** | 24439.90 / 24446.95 / 24433.10 / 24445.45 |
| **14** | 2026-11-06 | BULLISH | 11:20:00 | 11:20:00 | 24,605.60 | 24,540.93 | 24,702.60 | 13:13:00 | `TARGET_HIT` | 113 | **+97.00** | 24697.55 / 24716.25 / 24696.10 / 24715.90 |

---

## 4. Transaction Costs, Taxes & Slippage Audit

### 4.1 Instrument Tradability: Cash Spot vs. Derivatives
* **Critical Finding:** NIFTY 50 Spot (`^NSEI`) is an **untradable theoretical index**. A trader cannot directly buy or sell cash spot units.
* **Tradable Execution Vehicles:**
  1. **NIFTY Futures:** Trades at lot sizes of 25 units (approx contract value = ₹6,00,000 at 24,000 index). Subject to basis fluctuation (futures premium/discount) and rollover decay.
  2. **NIFTY Options:** Buying Call options (ITM/ATM). Subject to Delta attenuation ($\Delta \approx 0.50 - 0.70$), bid-ask spreads, implied volatility crush, and intraday Theta decay (especially on multi-hour holds like Trade 14: 113 minutes).

### 4.2 Statutory & Brokerage Cost Architecture (Indian Equity Derivatives)
The following statutory fee schedule governs NIFTY Futures trading on the National Stock Exchange (NSE) post-October 2024 Budget revision:

| Cost Component | Regulatory Rate / Basis | Cost per Round-Trip (Index Points on 1 Lot = 25) |
| :--- | :--- | :---: |
| **Securities Transaction Tax (STT)** | 0.02% on Sell Turnover (~₹6,00,000) | **~4.80 pts** |
| **Exchange Turnover Charges (NSE)** | ~0.00173% on Total Turnover (Buy + Sell) | **~0.83 pts** |
| **GST (Goods & Services Tax)** | 18% on (Brokerage + Exchange Charges) | **~0.44 pts** |
| **SEBI Turnover Fee** | ₹10 per Crore turnover | **~0.01 pts** |
| **Stamp Duty (State)** | 0.002% on Buy Turnover (~₹6,00,000) | **~0.48 pts** |
| **Brokerage (Discount Broker)** | Flat ₹20 per order (₹40 round trip) | **~1.60 pts** |
| **Subtotal Statutory & Brokerage Friction** | — | **~8.16 pts / trade** |

### 4.3 Net P&L Under Realistic Friction Models

Three friction models were applied to the 12 resolved trades:
* **Model 1 (Low Friction — Idealized Futures):** 5.0 index pts round trip (Statutory STT + minimal fees; zero slippage).
* **Model 2 (Moderate Friction — Realistic Futures):** 8.5 index pts round trip (Statutory + brokerage + 1.0 pt bid-ask spread + 1.0 pt stop slippage).
* **Model 3 (Conservative Friction — High Slippage / Fast Market):** 12.0 index pts round trip (Statutory + brokerage + 2.0 pt spread + 3.0 pt adverse stop fill).

| Metric | Gross Backtest (Zero Friction) | Model 1 (5.0 pts/trade) | Model 2 (8.5 pts/trade) | Model 3 (12.0 pts/trade) |
| :--- | :---: | :---: | :---: | :---: |
| **Total Realized P&L** | **+203.98 pts** | **+143.98 pts** | **+101.98 pts** | **+59.98 pts** |
| **Realized ₹ P&L (1 Lot = 25)** | ₹5,099.50 | ₹3,599.50 | ₹2,549.50 | ₹1,499.50 |
| **Average Win** | +70.50 pts | +65.50 pts | +62.00 pts | +58.50 pts |
| **Average Loss** | -21.22 pts | -26.22 pts | -29.72 pts | -33.22 pts |
| **Payoff Ratio (Win/Loss)** | 3.32 | 2.50 | 2.09 | 1.76 |
| **Profit Factor** | 2.37 | 1.79 | 1.49 | 1.26 |
| **Nov 4 P&L (4 Trades)** | **+23.65 pts** | **+3.65 pts** | **-10.35 pts (Loss)** | **-24.35 pts (Loss)** |
| **Nov 2 P&L (4 Trades)** | **-4.83 pts** | **-24.83 pts** | **-38.83 pts** | **-52.83 pts** |
| **Max Trade-Sequence DD** | **73.35 pts** | **88.35 pts** | **98.85 pts** | **109.35 pts** |

**Key Takeaway:** The strategy retains a positive net aggregate expectancy only because of an exceptionally high payoff ratio (3.32) during massive trend days. On non-trending or choppy sessions (Nov 4), friction completely erodes the profit, turning a +23.65 pt gross gain into a **-10.35 pt net loss**.

---

## 5. Forensic Analysis of Unresolved Positions

The two unresolved positions from Milestone P2.2 were forensically traced:

### 5.1 Trade 5 (November 2, 2026)
* **Signal Timestamp:** 13:35:00 IST | **Entry Price:** 23,230.45 at 13:35:00 IST
* **Structural Levels:** Stop Loss = `23,205.64` (Risk = 24.81 pts) | Target = `23,352.55` (Target Dist = 122.10 pts)
* **Intraday Progression:**
  * Active holding period: 100 continuous 1-minute bars (13:35 to 15:15 IST).
  * Minimum Low: `23,207.05` (Stop of 23,205.64 was defended by just 1.41 points; never breached).
  * Maximum High in continuous session: `23,338.65` (Target of 23,352.55 was missed by 13.90 points).
  * Continuous Session Close (15:14:00): `23,330.35`.
  * **Unrealized MTM P&L at Cutoff:** $23,330.35 - 23,230.45 = \mathbf{+99.90\text{ points}}$.
* **Post-Gap Isolation Proof:** The dataset has an isolated post-gap flat print at 15:29:00 with Open=High=Low=Close = `23,440.80`. If naively evaluated, this bar would have crossed Target (23,352.55). The engine's `is_isolated_post_gap = True` invariant successfully bypassed this candle, preventing an unverified +122.10 pt windfall.

### 5.2 Trade 7 (November 3, 2026)
* **Signal Timestamp:** 14:25:00 IST | **Entry Price:** 23,680.80 at 14:25:00 IST
* **Structural Levels:** Stop Loss = `23,638.60` (Risk = 42.20 pts) | Target = `23,746.25` (Target Dist = 65.45 pts)
* **Intraday Progression:**
  * Active holding period: 50 continuous 1-minute bars (14:25 to 15:15 IST).
  * Minimum Low: `23,671.10` (Stop of 23,638.60 never breached).
  * Maximum High in continuous session: `23,736.45` (Target of 23,746.25 missed by 9.80 points).
  * Continuous Session Close (15:14:00): `23,729.80`.
  * **Unrealized MTM P&L at Cutoff:** $23,729.80 - 23,680.80 = \mathbf{+49.00\text{ points}}$.

### 5.3 Risk & Reporting Governance of Unresolved Trades
* **P&L Exclusion:** Both trades are strictly excluded from realized P&L ($0.00\text{ pts}$ recognized). This is mathematically correct since no exit order was simulated.
* **Risk Reporting Invariant:** An unresolved position must **NEVER be classified as zero-risk**:
  1. In a live environment, an unresolved intraday position is forcibly squared off by broker RMS between 15:15 and 15:25 IST, subjecting the trader to market slippage and broker square-off penalty charges (₹50 + GST).
  2. If carried overnight in futures, the position is exposed to overnight gap risk. While Nov 3 and Nov 4 opened higher, historical overnight gaps on NIFTY frequently exceed 150 to 300 points against the position.
  3. The maximum potential loss was the initial stop distance ($24.81\text{ pts}$ on Trade 5, $42.20\text{ pts}$ on Trade 7).

---

## 6. Independently Recalculated Performance & Risk Metrics

Reconstructed directly from the 14-trade ledger:

```
Total Qualifying Setups:         32
Executed In-Flight Positions:    14 (12 Resolved, 2 Unresolved)
Skipped Overlapping Signals:     18
Resolved Wins (Target Hit):      5
Resolved Losses (Stop Hit):      7
Unresolved (Dataset Cutoff):     2

Gross Realized Points P&L:       +203.98 pts
Gross Wins Points:               +352.50 pts
Gross Losses Points:             -148.52 pts
Average Win:                     +70.50 pts
Average Loss:                    -21.22 pts
Payoff Ratio (Avg Win / Loss):   3.32
Profit Factor:                   2.373
Resolved Win Rate:               41.67% (5 / 12)
Eligible Win Rate (incl Unres):  35.71% (5 / 14)

Consecutive Losses (Max):        3 (Trades 8, 9, 10 on Nov 4: -73.35 pts drawdown)
Consecutive Wins (Max):          2 (Trade 13 into Trade 14)

Daily-Close Max Drawdown:        4.83 pts  (Nov 2 close)
Trade-Sequence Max Drawdown:     73.35 pts (Peak +44.22 on Nov 3 to Trough -29.13 on Nov 4)
```

### Skipped-Signal Attribution Impact
Under `INDEPENDENT_SIGNAL_EVENTS` (where every signal is taken as an independent position), performance on November 4 collapses:
* `SINGLE_ACTIVE_SEQUENCE`: 4 trades (1 win, 3 losses), **+23.65 pts**.
* `INDEPENDENT_SIGNAL_EVENTS`: 9 trades (1 win, 8 losses), **-62.58 pts**.
The `SINGLE_ACTIVE_SEQUENCE` gating policy shielded the backtest from 5 consecutive stop losses during the morning chop on November 4.

---

## 7. Historical Sample Quality & Regime Selection Bias

### 7.1 Statistical Sample Adequacy
* **Dataset Duration:** Exactly 5 consecutive sessions (Nov 2–Nov 6, 2026).
* **Sample Size:** $N = 12$ resolved trades.
* **Confidence Interval Analysis:**
  Using the Wilson score interval at a 95% confidence level for $N = 12$ and $k = 5$:
  $$\text{95\% CI for Win Rate} = [\mathbf{19.3\%}, \mathbf{68.0\%}]$$
  A sample where the true win rate could plausibly range between 19.3% and 68.0% has **zero statistical significance**. No production capital allocation can be justified from 12 trades.

### 7.2 Severe Regime Selection Bias
An inspection of the underlying market conditions across the five sessions reveals an extreme, one-way trending environment:

| Session Date | Day | Open | High | Low | Close | Session Range | Daily Net Change | Regime Character |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **2026-11-02** | Mon | 23,222.30 | 23,440.80 | 23,207.05 | 23,440.80 | 233.75 pts | **+218.50 pts (+0.94%)** | Strong Bullish Trend |
| **2026-11-03** | Tue | 23,582.25 | 23,810.85 | 23,482.80 | 23,810.85 | 328.05 pts | **+370.05 pts (+1.58%)** | Strong Bullish Trend |
| **2026-11-04** | Wed | 23,742.25 | 23,960.60 | 23,696.15 | 23,960.60 | 264.45 pts | **+149.75 pts (+0.63%)** | Bullish Continuation |
| **2026-11-05** | Thu | 24,378.05 | 24,579.90 | 24,296.30 | 24,536.60 | 283.60 pts | **+576.00 pts (+2.40%)** | Massive Bull Rally |
| **2026-11-06** | Fri | 24,538.20 | 25,030.35 | 24,388.05 | 25,030.35 | 642.30 pts | **+493.75 pts (+2.01%)** | Historic Trend Day |

**Regime Bias Findings:**
1. Across the 5 trading days, NIFTY exploded from **23,222.30 to 25,030.35 — a historic gain of +1,808.05 points (+7.78%) in a single week**.
2. **100% of the 32 qualifying setups and 14 executed trades were BULLISH**. Zero bearish trades were taken.
3. **Zero Range-Bound or Bearish Regimes:** The dataset contains no sideways consolidation days, no distribution days, and no bear market selloffs.
4. **Beta Inflation:** In a market surging 1,800 points, almost any trend-following or momentum breakout model will exhibit positive drift. The reported +203.98 points reflects market beta capture during an exceptional rally, not demonstrated edge across diverse regimes.

---

## 8. Prioritized Defects & Recommended Remediation

| Priority | Component / Defect | Description & Impact | Recommended Architectural Remediation |
| :---: | :--- | :--- | :--- |
| **P1** | **Off-Tick & Unrounded Execution** | Exits and stops log non-tradable fractional floats (e.g., 23,801.74). | Enforce tick-discretization rounding to nearest exchange tick (0.05 index points) in `_activate_pending_signal` and `_evaluate_exit_conditions`. |
| **P1** | **Zero Friction Assumption in Headline Metric** | Reporting +203.98 pts without friction misleads users on executable returns. | Add mandatory net performance modeling to UI/API; deduct minimum statutory STT (0.02%) + standard futures friction (8.5 pts/trade). |
| **P2** | **Zero Stop Slippage Modeling** | Stop losses fill at exact trigger price regardless of candle velocity. | Introduce configurable adverse stop slippage model (`default_slippage_points` $\ge 1.5$ pts) for all `STOP_LOSS_HIT` classifications. |
| **P2** | **Unresolved Trade Risk Transparency** | Finalizing unresolved trades at 0.00 pts masks capital at risk at market close. | Display peak open risk and mark-to-market valuation at cutoff alongside realized P&L. |
| **P3** | **Extreme Regime & Dataset Limitation** | 5 days of data cannot establish statistical validity or strategy survivability. | Expand historical store to multi-month data (at least 60–120 sessions) covering bear, sideways, and volatile regimes before live consideration. |

---

## 9. Final Verification Verdict

### **Verdict:** **`P2_ACCEPTED_AS_THEORETICAL_RESEARCH_BENCH`**
### **Production Readiness:** **`NOT_READY_FOR_CAPITAL_ALLOCATION`**

**Reasoning:**
1. **Engine Invariants Upheld:** The sequential replay, state tracking, and arithmetic are robust and mathematically proven.
2. **Backtest Realism Gap:** The +203.98 spot points represent an idealized, friction-free simulation on an untradable cash index with exact off-tick fills.
3. **Friction Impact:** Under real-world NIFTY futures transaction taxes and slippage, aggregate profits drop by 50% to 70% (+59.98 to +101.98 pts), and choppy sessions turn into net losses.
4. **Regime Overfitting:** The entire test occurred during an unprecedented 1,800-point bull rally with zero bear or sideways market representation. The sample size ($N=12$) is statistically unverified.
5. **Operational Directive:** The workbench is valuable for local research and setup scoring visualization, but must not be used for live capital trading.
