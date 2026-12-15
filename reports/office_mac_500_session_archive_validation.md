# TradeLens AI — Office Mac: 500-Session NSE Historical Archive Validation Report

**Machine:** Office Mac (`Abhisheks-MacBook-Air.local`)  
**Repository:** `/Users/abhisheksuman/Documents/GitHub/tradelens-ai`  
**Branch:** `main`  
**HEAD:** `1b45e639487ebe5c1904bf39e0f551bd38bb7780`  
**Archive Directory (Outside Repo):** `/tmp/tradelens_public_data/daily_research_500_sessions/` (`880 MB`)  
**Existing 91-Session Archive (Unchanged):** `/tmp/tradelens_public_data/daily_research/` (`164 MB`)  
**Manifest:** `/tmp/tradelens_public_data/daily_research_500_sessions/dataset_manifest.json`  
**Acquisition Script:** [acquire_and_validate.py](file:///Users/abhisheksuman/Documents/GitHub/tradelens-ai/scratch/daily_research/acquire_and_validate.py)  
**Final Verdict:** **`500_SESSION_ARCHIVE_ACQUIRED_AND_VALIDATED`**

---

## 1. Acquisition Summary & Disk Usage

- **Target Range:** `2024-12-01` through `2026-12-14` (`531` calendar weekdays checked)
- **Actual Trading Sessions Acquired:** **`502` sessions** (`2024-12-02` to `2026-12-14`) across **all three datasets** (NSE Indices, NSE CM, NSE F&O)
- **Missing / Exchange Holidays (HTTP 404):** `29` dates (e.g., `2024-12-25`, `2025-02-26`, `2025-03-14`, `2025-03-31`, `2025-04-10`, `2025-04-14`, `2025-04-18`, `2025-05-01`, `2025-08-15`, `2025-08-27`, etc.)
- **Failed Downloads:** **`0`**
- **Schema Variants:** `1` each for `nse_indices`, `nse_cm`, and `nse_fo` (100% consistent UDiFF & Index schemas across all 502 sessions)
- **Disk Usage (`/tmp/tradelens_public_data/daily_research_500_sessions/`):** **`880 MB`** total
  - `raw/indices/`: `8.3 MB`
  - `raw/cm/`: `89 MB`
  - `raw/fo/`: `573 MB`
  - `normalized/`: `209 MB`

---

## 2. Dataset Integrity Validation (502 Sessions)

| Metric | NSE Daily Indices | NSE Cash Market (CM) | NSE F&O (FO) |
| :--- | :---: | :---: | :---: |
| Valid Sessions | `502` | `502` | `502` |
| Total Raw Rows | `73,548` | `1,633,071` | `18,920,158` |
| Normalized Research Rows | `64,357` | `1,158,553` (`EQ` series) | `1,347,524` (`NIFTY` + `BANKNIFTY` `IDF`/`IDO`) |
| Duplicate Keys | **`0`** | **`0`** | **`0`** |
| Bad / Anomalous OHLC | `6` | `192` | `240` traded bad OHLC + `71` traded zero-open anomalies |
| Zero-Volume / Untraded Rows | `9,185` (`'-'` EOD/fixed-income) | `0` | `11,170,888` (`TtlTradgVol == 0`) |
| Missing `OpnIntrst` | N/A | N/A | **`0`** |

- **F&O Instrument Breakdown (All Underlyings):** `STO` (`16,067,699`), `STF` (`318,133`), `IDO` (`2,526,544`), `IDF` (`7,782`).
- **CM `EQ` Symbol Continuity:** `3,111` unique `EQ` symbols observed across the 502 sessions (`1,397` present in all `502` sessions; `1,714` partial `< 502` sessions due to new listings, delistings, series transitions, or suspensions). This confirms why point-in-time trailing universe selection is mandatory in the corrected walk-forward methodology.

---

## 3. Hash Integrity & Official Source Cross-Checks

- **SHA-256 Manifest Spot-Check:** `9 / 9` raw files sampled across start (`2024-12-02`), midpoint, and end (`2026-12-14`) matched `dataset_manifest.json` SHA-256 hashes with **`0` failures**.
- **Raw-to-Normalized Cross-Checks (`2024-12-02`):**
  - `RELIANCE` (`EQ` in `BhavCopy_NSE_CM_0_0_0_20241202_F_0000.csv.zip`): Raw `ClsPric = 1309.15` vs. Normalized `close = 1309.15` (**Exact Match**).
  - `Nifty 50` (in `ind_close_all_02122024.csv`): Raw `Closing Index Value = 24276.05` vs. Normalized `close = 24276.05` (**Exact Match**).

---

## 4. Remaining Limitations

1. **Daily (`1d`) Resolution Only:** Official free NSE archives provide End-of-Day OHLCV + OI only; intraday (`1m`/`3m`/`5m`/`15m`) validation remains dependent on Home Mac Angel One SmartAPI acquisition.
2. **Corporate Actions:** Raw NSE CM BhavCopy prices are unadjusted for splits/bonuses; any multi-year price-continuity study should detect split/bonus discontinuities before computing multi-day returns or ATR.

---

## 5. Exact Reproducibility Commands

```bash
# 1. Acquire and validate the 502-session archive into a separate directory
backend/.venv/bin/python3.12 scratch/daily_research/acquire_and_validate.py \
  --start-date 2024-12-01 \
  --end-date 2026-12-14 \
  --out-dir /tmp/tradelens_public_data/daily_research_500_sessions \
  --pacing 0.10

# 2. Verify disk usage and archive counts
du -sh /tmp/tradelens_public_data/daily_research_500_sessions/ /tmp/tradelens_public_data/daily_research/
```
