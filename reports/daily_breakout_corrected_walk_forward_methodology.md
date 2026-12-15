# TradeLens AI — 502-Session Corrected Daily Breakout Walk-Forward Methodology

**Machine:** Office Mac (`Abhisheks-MacBook-Air.local`)  
**Repository:** `/Users/abhisheksuman/Documents/GitHub/tradelens-ai`  
**Archive:** `/tmp/tradelens_public_data/daily_research_500_sessions/` (`502` sessions: `2024-12-02` to `2026-12-14`)  
**Implementation:** [run_corrected_walk_forward.py](file:///Users/abhisheksuman/Documents/GitHub/tradelens-ai/scratch/daily_research/run_corrected_walk_forward.py)  
**Unit Tests:** [test_corrected_walk_forward.py](file:///Users/abhisheksuman/Documents/GitHub/tradelens-ai/scratch/daily_research/test_corrected_walk_forward.py)

---

## 1. Corporate-Action & ISIN Identity Policy

1. **ISIN-Keyed Security Identity:** All `1,158,553` `EQ` rows (`3,131` unique `ISIN`s) are indexed by `ISIN` rather than ticker symbol, eliminating breaks across `99` observed ticker renames (e.g., `LTIM -> LTM`).
2. **Official Corporate-Action Probe:** `www.nseindia.com/api/corporates-corporateActions` (`HTTP 403`) and `api.bseindia.com` (`Access Denied`) block automated script access, and NSE CM `PrvsClsgPric` is unadjusted on split/bonus ex-dates.
3. **Conservative Exclusion Policy:** Rather than inferring unverified split/bonus/demerger adjustment factors from price gaps, all `241` overnight discontinuities (`abs(Open[t] - Close[t-1]) / Close[t-1] > 35%`, affecting `220` unique `ISIN`s) are logged in `corporate_action_ledger.json` and their `[-20, +10]`-session windows are **excluded from signal generation**.

---

## 2. Point-in-Time Universe & Frozen Strategy Definitions

- **Point-in-Time Top-100 Universe:** On closed bar `t`, select `ISIN`s that traded on `t`, have `>= 18` valid sessions in `[t-20 : t]`, and are not in an excluded corporate-action window; rank by trailing 20-session average daily turnover descending (top `100`).
- **Four Frozen Variants (`ATR(14)` at `Close[t]`, `Entry = Open[t+1]`, `SL = Entry - 1*ATR`, `Target = Entry + 2*ATR`, `10`-bar horizon):**
  - **A. Baseline:** `Close[t] > max(High[t-20:t])`.
  - **B. Enhanced:** Baseline + `body_ratio >= 0.45`, `close_location >= 0.65`, `Volume[t] >= 1.2 * AvgVol20[t]`.
  - **C. Baseline + Regime:** Baseline gated by `Nifty 50` `UPTREND` (`k=2` confirmed pivots).
  - **D. Enhanced + Regime:** Enhanced gated by `Nifty 50` `UPTREND`.

---

## 3. Execution, Suspension & Portfolio Simulation Rules

- **Gap-Through Fills (`k > entry_bar`):** `Open[k] <= SL` exits at `Open[k]`; `Open[k] >= Target` exits at `Open[k]`. Same-bar touch uses conservative **stop-first**.
- **Suspensions/Missing Bars:** Missing bars do NOT exit at previous close; positions still open at horizon/end are tracked as `UNRESOLVED_SUSPENDED` with stale mark age and tied-up capital.
- **Portfolio Simulator:** `₹10,00,000` initial capital, max `10` concurrent slots (`10%` current MTM equity/slot capped by `cash`), no leverage, deterministic priority by trailing 20-session turnover descending then `symbol` ascending, `5 bps` entry + `5 bps` exit (`10 bps` base) + `20/30/50 bps` sensitivity.

---

## 4. Walk-Forward Design (Pre-Specified Boundaries)

- **Warm-Up:** Sessions `0..61` (`62` sessions: `2024-12-02` to `2025-02-28`).
- **OOS Window:** Sessions `62..501` (`440` sessions: `2025-02-28` to `2026-12-14`), evaluated both as a **continuous 440-session chronological portfolio** and as **11 consecutive `40`-session folds** with a `10`-session tail purge so trades resolve within each fold.
