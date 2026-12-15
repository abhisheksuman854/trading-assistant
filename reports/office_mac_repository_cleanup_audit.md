# TradeLens AI — Office Mac Repository Cleanup: Phase 1 Inventory & Classification

- **Audit Date:** 2026-12-11
- **Machine / Hostname:** Office Mac (`Abhisheks-MacBook-Air.local`)
- **Repository Root:** `/Users/abhisheksuman/Documents/GitHub/tradelens-ai`
- **Branch / `HEAD`:** `main` @ `0c831a304801f3f440ba0389f56de6500186d897`
- **Mode:** Strictly Read-Only Audit (zero deletions, moves, modifications, or Git changes performed)
- **Final Verdict:** **`CLEANUP_CANDIDATES_IDENTIFIED`**

---

## 1. Repository Baseline

| Metric | Observed Value |
|---|---|
| Hostname | `Abhisheks-MacBook-Air.local` |
| Repository Root | `/Users/abhisheksuman/Documents/GitHub/tradelens-ai` |
| Branch / `HEAD` | `main` (`0c831a304801f3f440ba0389f56de6500186d897`) |
| Tracked Files (`git ls-files`) | `123` |
| Untracked Non-Ignored Files (`git status --short`) | `3` (all under `reports/`, zero modified tracked files) |
| Existing User Modifications | None (`0` modified/deleted tracked files) |
| Total Workspace Size (`du -sh .`) | `9.3 MB` |

### `git status --short` (Complete Output at Audit Start)
- `?? reports/phase2b_nifty_2026_12_11_recommendation_evidence.md` (`5,219` bytes)
- `?? reports/product_p2_2_trade_execution_integrity_report.md` (`0` bytes — empty file)
- `?? reports/tradelens_recommendation_accuracy_baseline_audit.md` (`16,933` bytes)

### Largest Directories (`du -sh`)
1. `backend/` — `4.6 MB` (includes ~`2.13 MB` / `2,235,979` bytes in `__pycache__/` bytecode across `backend/`, plus `184 KB` `backend/.venv/`)
2. `.git/` — `3.3 MB` (Git object database & history; preserved untouched)
3. `data/` — `472 KB` (`4` tracked NIFTY historical & checkpoint files; preserved untouched)
4. `reports/` — `276 KB` (`23` Markdown reports: `20` tracked `phase3e_*`, `3` untracked)
5. `scratch/` — `208 KB` (`8` tracked Phase 2 benchmark/sample scripts & JSON artifacts)
6. `runtime_logs/` — `132 KB` (`.gitignore`d local runtime logs from `2026-12-11` session)
7. `docs/` — `28 KB` (`COMMAND_HUB.md`, `operations/STAGE_B_SETUP.md`)
8. `runtime_state/` — `20 KB` (`.gitignore`d local supervisor/heartbeat state from `2026-12-11`)
9. `deploy/` — `16 KB` (`deploy/launchd/README.md`, `deploy/scripts/run_launchd_service.sh`)
10. `.ops_state/` — `8.0 KB` (`stage_b_progress.json`, `.stage_b_progress.lock`)
11. `.firebase/` — `4.0 KB` (`.gitignore`d `hosting.ZnJvbnRlbmQ.cache`, `90` bytes)

---

## 2. File Inventory & Classification (Categories A–J)

All `136` non-`.git` / non-`.venv` / non-`__pycache__` files were inventoried:

| Cat. | Classification | Count | Examples & Key Details |
|---|---|---|---|
| **A** | **Essential Source Code** | `36` | `backend/app/main.py` (`58,260` B), `backend/app/core/*.py` (`13` modules), `backend/app/data/*.py` (`11` data providers/stores excluding `ledger_store.json`), `backend/app/runtime/*.py` (`9` runtime/security/Stage B modules), `backend/app/scripts/acquire_historical_spot.py` (`7,094` B), `backend/app/scripts/audit_provider_post_1515.py` (`37,549` B), `backend/cli_scanner.py` (`6,020` B), `frontend/index.html` (`202,540` B), `deploy/scripts/run_launchd_service.sh` (`9,490` B). **Keep all.** |
| **B** | **Tests & Test Fixtures** | `38` | `37` `backend/tests/test_*.py` unit/audit suites + `backend/test_api.py` (`1,968` B). **Keep all.** |
| **C** | **Database Migrations & Schemas** | `0` | None present in repository (`0` SQL/Alembic/migration files; storage is JSON/CSV-based). |
| **D** | **Current Architecture & Project Docs** | `4` | `README.md` (`6,503` B, `2026-11-12`), `docs/COMMAND_HUB.md` (`4,714` B, `2026-11-12`), `docs/operations/STAGE_B_SETUP.md` (`17,137` B, `2026-11-12`), `deploy/launchd/README.md` (`635` B, `2026-11-12`). **Keep all.** |
| **E** | **Historical Phase Reports & Audit Docs** | `22` | `20` tracked `reports/phase3e_*.md` milestone/audit reports (`Nov 11–13`) + `2` new Dec 11 audits (`tradelens_recommendation_accuracy_baseline_audit.md`, `phase2b_nifty_2026_12_11_recommendation_evidence.md`). Note: `reports/phase3e_5_2_6_stage_b_provisioning_report.md` (`5,765` B) is directly referenced as a CLI/mise output target by `stage_b_setup.py`, `cli.py`, `mise.toml`, `COMMAND_HUB.md`, and `STAGE_B_SETUP.md`. |
| **F** | **Duplicate / Empty / Superseded Docs** | `1` | `reports/product_p2_2_trade_execution_integrity_report.md` (`0` bytes, `UNTRACKED`, `2026-12-01 10:07`, `0` refs) — empty placeholder with no content. (Additionally, `reports/phase3e_5_2_7_1_home_mac_local_verification.md` through `phase3e_5_2_8_home_mac_stage_b_readiness_report.md` form sequential audit chains—best archived, not deleted.) |
| **G** | **Temporary Logs, Caches & Debug Artifacts** | `18` | `.DS_Store` (`10,244` B, `IGNORED`), `.firebase/hosting.ZnJvbnRlbmQ.cache` (`90` B, `IGNORED`), `runtime_logs/backend.stdout.log` (`89,491` B, `IGNORED`, `2026-12-11`), `runtime_logs/frontend.stdout.log` (`0` B, `IGNORED`), `runtime_state/` (`6` files, `3,067` B total, `IGNORED` — active supervisor/pid/heartbeat while local runtime is running), plus `8` tracked `scratch/*` Phase 2 scripts/samples (`202,165` B total, `Nov 9–11`), and `2,235,979` B of `__pycache__/*.pyc` bytecode. |
| **H** | **Unused or Unreferenced Source Files** | `0` | Reference analysis confirmed all `backend/app/core/*.py`, `backend/app/data/*.py`, `backend/app/runtime/*.py`, `backend/app/scripts/*.py`, `backend/cli_scanner.py`, and `backend/test_api.py` are imported or referenced by runtime, tests, docs, or `mise.toml`. (`yfinance_provider.py` has `0` runtime imports in `main.py` today, only doc/report mentions—classified under Manual Review, not auto-delete.) |
| **I** | **Local Config & Sensitive Files** | `8` | `.env.example` (`1,586` B, `TRACKED`), `.gitignore` (`479` B, `TRACKED`), `.firebaserc` (`59` B, `TRACKED`), `firebase.json` (`270` B, `TRACKED`), `mise.toml` (`7,488` B, `TRACKED`), `backend/requirements.txt` (`162` B, `TRACKED`), `.ops_state/stage_b_progress.json` (`7,348` B, `TRACKED`), `.ops_state/.stage_b_progress.lock` (`0` B, `TRACKED`). Note: `.env` is absent on this Office Mac. **Keep all.** |
| **J** | **Historical Market Datasets & Provenance** | `5` | `data/checkpoints/checkpoint_nifty_2026-11-02_2026-11-06.json` (`569` B), `data/checkpoints/raw_nifty_2026-11-02_2026-11-06_chunk_0.json` (`129,933` B), `data/historical/spot/NIFTY/manifests/manifest_nifty_69ca9b77.json` (`4,091` B), `data/historical/spot/NIFTY/year=2026/month=11/candles_NIFTY_2026_11.csv` (`341,381` B), and `backend/app/data/ledger_store.json` (`6,647` B). **Preserve all untouched.** |

---

## 3. Reference & Dependency Analysis Highlights

- **All `backend/app/` modules are active or test-verified:** Every module under `core/`, `data/`, `runtime/`, and `scripts/` has verified imports or test coverage (`1`–`33` cross-references each).
- **`scratch/` scripts (`benchmark_and_sample_phase2a.py`, `benchmark_and_sample_phase2b.py`, `generate_phase2c_samples.py`, `profile_and_benchmark.py`)**: All `4` have `0` incoming code/test references; the `3` `sample_nifty_*.json` / `sample_phase2c_setups.json` files are outputs of those scripts. `scratch/provider_probe_audit_2026-11-06.json` is referenced by prior audit reports.
- **Stage B Report Coupling:** `reports/phase3e_5_2_6_stage_b_provisioning_report.md` must stay at its exact path because `cli.py:1068`, `stage_b_setup.py:3166`, `mise.toml:121`, `docs/COMMAND_HUB.md:66`, and `docs/operations/STAGE_B_SETUP.md:54` reference it.

---

## 4. Documentation Consolidation Recommendation

Keep active root/ops docs at top level (`README.md`, `docs/COMMAND_HUB.md`, `docs/operations/STAGE_B_SETUP.md`, `deploy/launchd/README.md`) and keep `reports/phase3e_5_2_6_stage_b_provisioning_report.md` in `reports/` (since `mise`/CLI writes to it). Move completed point-in-time Phase 3E milestone reports (`phase3e_5_2_6_1` through `phase3e_5_2_8_3`, excluding `phase3e_5_2_6_stage_b_provisioning_report.md`) into an archive subfolder such as `reports/archive/phase3e/` so `reports/` surfaces only active baseline/live audits while preserving 100% of historical decisions and evidence.

---

## 5. Proposed Cleanup Plan (Awaiting Owner Approval)

### List 1 — Safe Cleanup Candidates (Disposable Generated / Empty Artifacts)
| Relative Path | Size | Git Status | Justification & Evidence |
|---|---|---|---|
| `reports/product_p2_2_trade_execution_integrity_report.md` | `0` B | `UNTRACKED` | Empty `0`-byte placeholder (`2026-12-01`), `0` references anywhere in repo |
| `.DS_Store` | `10,244` B | `IGNORED` | macOS Finder metadata; ignored by `.gitignore` |
| `.firebase/hosting.ZnJvbnRlbmQ.cache` | `90` B | `IGNORED` | Local Firebase hosting cache; ignored by `.gitignore` |
| `__pycache__/` directories (`backend/`) | `2,235,979` B | `IGNORED` | Regenerable Python `.pyc` bytecode caches |
| `runtime_logs/backend.stdout.log`, `runtime_logs/frontend.stdout.log` | `89,491` B | `IGNORED` | Local `2026-12-11` runtime logs; safe to clear **only after** stopping any running local supervisor (`runtime_state/supervisor.pid`) |

*Estimated Storage Reduction (List 1):* **~`2.34 MB` local disk caches/logs** (mostly `__pycache__` + `runtime_logs`, `0` impact on `.git/` history or tracked repo size).

### List 2 — Archive Candidates (Retain Under `reports/archive/phase3e/`)
- **19 completed Phase 3E reports** (`reports/phase3e_5_2_6_1_setup_dashboard_integrity_audit.md` and `phase3e_5_2_7_1` through `phase3e_5_2_8_home_mac_stage_b_readiness_report.md`, `~206 KB` total, `TRACKED`): completed historical verification/portability/Tailscale milestone records that clutter active `reports/` but carry important audit trails and cross-references. Do **not** archive `reports/phase3e_5_2_6_stage_b_provisioning_report.md` (actively targeted by `cli.py`/`mise.toml`).
- *Storage Reduction:* `0` bytes removed (reorganized for clarity).

### List 3 — Manual Review Required
| Relative Path | Size | Git Status | Reason for Manual Review |
|---|---|---|---|
| `scratch/*.py` & `scratch/sample_*.json` (`7` files) | `181,097` B | `TRACKED` | Phase 2 benchmark/sample generators & outputs (`Nov 9–10`); `0` runtime/test dependencies, but owner may want to keep `scratch/provider_probe_audit_2026-11-06.json` (`21,068` B) or archive the Phase 2 benchmarks |
| `backend/app/data/yfinance_provider.py` | `2,239` B | `TRACKED` | Unused by `main.py` runtime today (`0` Python imports), but serves as a documented free-tier market data fallback option |
| `runtime_state/*` (`6` files) | `3,067` B | `IGNORED` | Active supervisor PID/lock/heartbeat from `2026-12-11` local session; do not delete while supervisor is running |
| `reports/tradelens_recommendation_accuracy_baseline_audit.md` & `reports/phase2b_nifty_2026_12_11_recommendation_evidence.md` | `22,152` B | `UNTRACKED` | Active Dec 11 audit deliverables; keep until reviewed/committed |

*Potential Additional Tracked Reduction (if `scratch/*.py` & `sample_*.json` approved):* **~`181 KB`**.

---

## 6. Post-Cleanup Validation Plan

After any approved cleanup step:
1. **Git State:** `git status --short` and `git diff --stat` to confirm only approved files were removed/moved and `.gitignore` rules remain intact.
2. **Compilation & Imports:** `backend/.venv/bin/python3.12 -m compileall -q backend/app backend/tests backend/test_api.py backend/cli_scanner.py`.
3. **Regression Tests:** `PYTHONPATH=.:backend backend/.venv/bin/python3.12 -m unittest discover -s backend/tests -p 'test_*.py' -v` and `PYTHONPATH=.:backend backend/.venv/bin/python3.12 backend/test_api.py`.
4. **Dataset Checksum Verification:** Re-verify SHA-256 checksums of all `4` files under `data/checkpoints/` and `data/historical/spot/NIFTY/`.
5. **Documentation Link Check:** Confirm `cli.py`, `stage_b_setup.py`, `mise.toml`, `COMMAND_HUB.md`, and `STAGE_B_SETUP.md` still resolve every referenced doc/report path.

---

## 7. Final Verdict

**`CLEANUP_CANDIDATES_IDENTIFIED`**
