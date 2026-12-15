# TradeLens AI — 502-Session Corrected Daily Breakout Walk-Forward Results

**Machine:** Office Mac (`Abhisheks-MacBook-Air.local`)  
**Repository:** `/Users/abhisheksuman/Documents/GitHub/tradelens-ai`  
**Branch:** `main`  
**Archive:** `/tmp/tradelens_public_data/daily_research_500_sessions/` (`502` sessions: `2024-12-02` to `2026-12-14`)  
**Outputs:** `/tmp/tradelens_public_data/daily_research_500_sessions/benchmark/`  
**Unit Tests:** `7 / 7` passed (`scratch/daily_research/test_corrected_walk_forward.py`)  
**Final Verdict:** **`CORRECTED_BENCHMARK_WITH_MATERIAL_LIMITATIONS`**

> **Scope & Limitation Notice:** This is offline daily (`1d`) research only. Official free corporate-action adjustment APIs (`www.nseindia.com`, `api.bseindia.com`) returned `403`/`Access Denied`, so `241` unverified `>35%` overnight price-discontinuity windows across `220` `ISIN`s were excluded from signal generation rather than adjusted.

---

## 1. Continuous 440-Session OOS Portfolio Summary (`2025-02-28` to `2026-12-14`)

Initial Capital: `₹10,00,000` | Max `10` Concurrent Slots (`10%` MTM equity/slot) | `10 bps` Round-Trip Cost:

| Strategy | Closed Trades (Unres.) | Skipped Capacity | Win Rate | Trade Expectancy ± SE | Profit Factor | Portfolio Return | Portfolio Max DD | Ann. Vol | Avg Exposure | Avg Hold |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **A. Baseline** | `844` (`7`) | `1,435` | `34.48%` | `-0.1719% ± 0.1590%` | `0.916` | **`-15.550%`** | `29.368%` | `14.98%` | `65.59%` | `4.38` |
| **B. Enhanced** | `687` (`7`) | `303` | `34.50%` | `-0.1529% ± 0.1849%` | `0.928` | **`-11.394%`** | `21.226%` | `12.76%` | `57.74%` | `4.29` |
| **C. Baseline + `UPTREND`** | `281` (`3`) | `398` | `41.28%` | `+0.3745% ± 0.2749%` | `1.213` | **`+10.649%`** | `8.253%` | `8.01%` | `21.98%` | `4.37` |
| **D. Enhanced + `UPTREND`** | `205` (`4`) | `98` | `38.05%` | `+0.0318% ± 0.3254%` | `1.016` | **`+0.428%`** | `4.775%` | `5.70%` | `15.36%` | `4.17` |

*(SE = sample standard deviation / $\sqrt{n}$; 95% CI = $\text{mean} \pm 1.96 \times \text{SE}$. Even `C_Baseline_Uptrend` has $t = 1.36$, which is not statistically significant at $p < 0.05$.)*

---

## 2. Performance by `Nifty 50` Market Regime (Continuous OOS Closed Trades)

| Regime | `A_Baseline` (`n`, WR, Exp) | `B_Enhanced` (`n`, WR, Exp) |
| :--- | :---: | :---: |
| **`UPTREND`** | `n=223`, `39.01%`, **`+0.2983%`** | `n=180`, `38.33%`, **`+0.1232%`** |
| **`DOWNTREND`** | `n=166`, `30.72%`, **`-0.3893%`** | `n=116`, `35.34%`, **`+0.0570%`** |
| **`SIDEWAYS`** | `n=258`, `32.56%`, **`-0.5526%`** | `n=221`, `30.77%`, **`-0.5783%`** |
| **`TRANSITION`** | `n=197`, `35.03%`, **`-0.0225%`** | `n=170`, `34.71%`, **`-0.0355%`** |

---

## 3. 11 Non-Overlapping 40-Session OOS Folds (10-Session Tail Purge)

| Fold | Date Range | `A_Baseline` (`n`, Ret, MaxDD) | `C_Baseline_Uptrend` (`n`, Ret, MaxDD) |
| :---: | :--- | :---: | :---: |
| 1 | `2025-02-28`..`2025-05-02` | `51`, `+0.55%`, `7.48%` | `13`, `-5.13%`, `7.04%` |
| 2 | `2025-05-05`..`2025-06-27` | `49`, `-0.41%`, `6.43%` | `28`, `+4.29%`, `2.06%` |
| 3 | `2025-06-30`..`2025-08-25` | `60`, `-7.65%`, `9.77%` | `11`, `-0.82%`, `1.35%` |
| 4 | `2025-08-26`..`2025-10-23` | `64`, `+5.99%`, `2.83%` | `41`, `+4.13%`, `1.64%` |
| 5 | `2025-10-24`..`2025-12-19` | `70`, `-3.49%`, `5.23%` | `27`, `-1.20%`, `2.32%` |
| 6 | `2025-12-22`..`2026-02-18` | `73`, `+9.56%`, `6.23%` | `26`, `+3.11%`, `2.62%` |
| 7 | `2026-02-19`..`2026-04-22` | `46`, `-4.67%`, `10.74%` | `0`, `0.00%`, `0.00%` |
| 8 | `2026-04-23`..`2026-06-19` | `74`, `-1.90%`, `5.61%` | `25`, `-4.17%`, `5.62%` |
| 9 | `2026-06-22`..`2026-08-17` | `76`, `-5.14%`, `7.98%` | `23`, `+1.54%`, `1.89%` |
| 10 | `2026-08-18`..`2026-10-14` | `65`, `-8.87%`, `9.01%` | `9`, `-0.53%`, `0.85%` |
| 11 | `2026-10-15`..`2026-12-14` | `71`, `+9.01%`, `3.21%` | `54`, `+8.75%`, `3.21%` |

---

## 4. Sensitivity & Sample Trade Reconciliation

### 4.1 Cost & Top-Winner Sensitivity
- **Cost Sensitivity (Portfolio Return):**
  - `A_Baseline`: `-15.55%` (`10 bps`), `-22.37%` (`20 bps`), `-28.63%` (`30 bps`), `-39.68%` (`50 bps`)
  - `B_Enhanced`: `-11.39%` (`10 bps`), `-17.25%` (`20 bps`), `-22.71%` (`30 bps`), `-32.52%` (`50 bps`)
  - `C_Baseline_Uptrend`: `+10.65%` (`10 bps`), `+7.58%` (`20 bps`), `+4.60%` (`30 bps`), **`-1.13%`** (`50 bps`)
  - `D_Enhanced_Uptrend`: `+0.43%` (`10 bps`), `-1.62%` (`20 bps`), `-3.63%` (`30 bps`), `-7.51%` (`50 bps`)
- **Top-1 Winner Removal:**
  - `A_Baseline`: removing `HINDCOPPER` (`2025-12-24`, `+20.44%`) -> expectancy `-0.1964%`.
  - `C_Baseline_Uptrend`: removing `TATSILV` (`2026-01-13`, `+13.25%`) -> expectancy `+0.3285%`.
  - `D_Enhanced_Uptrend`: removing `TATSILV` (`+13.25%`) -> expectancy `-0.0330%`.

### 4.2 Sample Trade OHLC Reconciliation (`cm_eq_isin_502.csv`)
- `IDEA` (`INE669E01016`): `sig=2025-04-01`, `entry=2025-04-02 @ 8.31` (raw `Open=8.31`), `exit=2025-04-04 @ 7.8629` (`LOSS`, raw `L=7.85`), net `-5.48%`.
- `AMBER` (`INE371P01015`): `sig=2025-07-10`, `entry=2025-07-11 @ 7720.0` (raw `Open=7720.0`), `exit=2025-07-11 @ 7483.75` (`LOSS`, raw `L=7380.0`), net `-3.16%`.
- `RELIANCE` (`INE002A01018`): `sig=2025-10-20`, `entry=2025-10-21 @ 1468.0` (raw `Open=1468.0`), `exit=2025-10-23 @ 1447.61` (`LOSS`, raw `L=1444.6`), net `-1.49%`.
- `SILVERBEES` (`INF204KC1402`): `sig=2026-01-12`, `entry=2026-01-13 @ 246.6` (raw `Open=246.6`), `exit=2026-01-19 @ 274.3` (`WIN`, raw `Open=274.3` gap-through-target), net `+11.12%`.
- `INFY` (`INE009A01021`): `sig=2026-12-07`, `entry=2026-12-08 @ 1218.0` (raw `Open=1218.0`), `exit=2026-12-14 @ 1182.55` (`LOSS`, raw `L=1179.4`), net `-3.01%`.

---

## 5. Reproducibility Commands

```bash
backend/.venv/bin/python3.12 -m unittest scratch/daily_research/test_corrected_walk_forward.py -v
backend/.venv/bin/python3.12 scratch/daily_research/run_corrected_walk_forward.py
```
