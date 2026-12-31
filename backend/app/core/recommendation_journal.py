"""Immutable local SQLite Recommendation Snapshot Journal (Phase 1).

Appends immutable, deduplicated snapshots of TradeLens recommendations
(NIFTY Intraday/Swing, NSE Equity BUY/WATCH/NO_TRADE, and Gatekeeper VETO)
into a local SQLite database under ``state_dir``.

Phase 1 scope ONLY:
- Append-only snapshot persistence and read-only querying.
- No outcome calculation, no MFE/MAE, no ledger modification, no self-learning.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger("tradelens.recommendation_journal")

JOURNAL_DB_FILENAME = "recommendation_journal.sqlite3"
CURRENT_SCHEMA_VERSION = 3
STRATEGY_VERSION_UNAVAILABLE = "STRATEGY_VERSION_UNAVAILABLE"
EXPECTED_COUNT_UNAVAILABLE = "EXPECTED_COUNT_UNAVAILABLE"

SUPPORTED_DECISIONS = frozenset(
    {
        "BUY",
        "SELL",
        "WATCH",
        "NO_TRADE",
        "VETO",
        "INSUFFICIENT_DATA",
        "INSUFFICIENT_HISTORY",
        "UNAVAILABLE",
    }
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_finite_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
        return out if math.isfinite(out) else None
    except (TypeError, ValueError):
        return None


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _opt_json(obj: Any) -> Optional[str]:
    if obj is None:
        return None
    return _canonical_json(obj)


def _decode_json_field(raw: Optional[str]) -> Any:
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class RecommendationSnapshotInput:
    """Normalized immutable recommendation snapshot ready for persistence."""

    symbol: str
    instrument_type: str
    horizon: str
    decision: str
    data_as_of: Optional[str]
    strategy_version: Optional[str]
    market_regime: Optional[str]
    data_source: Optional[str]
    data_freshness: Optional[str]
    reference_price: Optional[float]
    entry_condition: Optional[str]
    invalidation_condition: Optional[str]
    structural_levels: Optional[Dict[str, Any]]
    indicators: Optional[Dict[str, Any]]
    ranking: Optional[Dict[str, Any]]
    progression: Optional[Dict[str, Any]]
    decision_rationale: Optional[str]
    missing_evidence: Optional[List[str]]
    original_payload: Dict[str, Any]
    generated_at: Optional[str] = None

    def content_fingerprint(self) -> str:
        """Deterministic SHA-256 fingerprint of material recommendation content."""
        canonical = {
            "symbol": self.symbol,
            "instrument_type": self.instrument_type,
            "horizon": self.horizon,
            "decision": self.decision,
            "data_as_of": self.data_as_of,
            "strategy_version": self.strategy_version,
            "market_regime": self.market_regime,
            "data_source": self.data_source,
            "data_freshness": self.data_freshness,
            "reference_price": self.reference_price,
            "entry_condition": self.entry_condition,
            "invalidation_condition": self.invalidation_condition,
            "structural_levels": self.structural_levels,
            "indicators": self.indicators,
            "ranking": self.ranking,
            "progression": self.progression,
            "decision_rationale": self.decision_rationale,
            "missing_evidence": self.missing_evidence,
        }
        return hashlib.sha256(_canonical_json(canonical).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class BatchCaptureResult:
    """Explicit batch completeness report (never masks partial or failed writes)."""

    ok: bool
    batch_id: str
    source_type: str
    expected_count: int
    persisted_count: int
    deduplicated_count: int
    failed_count: int
    status: str  # COMPLETE | PARTIAL | FAILED | NO_RECOMMENDATIONS | UNAVAILABLE
    recommendation_ids: Tuple[str, ...]
    generation_event_id: Optional[str] = None
    event_source: Optional[str] = None
    category_coverage: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "batch_id": self.batch_id,
            "source_type": self.source_type,
            "generation_event_id": self.generation_event_id,
            "event_source": self.event_source,
            "expected_count": self.expected_count,
            "persisted_count": self.persisted_count,
            "deduplicated_count": self.deduplicated_count,
            "failed_count": self.failed_count,
            "status": self.status,
            "recommendation_ids": list(self.recommendation_ids),
            "category_coverage": self.category_coverage,
            "error": self.error,
        }


def _normalize_decision(raw: Any) -> str:
    val = str(raw or "UNAVAILABLE").strip().upper()
    if val in SUPPORTED_DECISIONS:
        return val
    return val or "UNAVAILABLE"


def adapt_nifty_recommendations(payload: Mapping[str, Any]) -> List[RecommendationSnapshotInput]:
    """Convert `/api/recommendations/nifty` payload into snapshot inputs."""
    recs = payload.get("recommendations")
    if not isinstance(recs, Sequence) or isinstance(recs, (str, bytes)):
        return []

    instrument = str(payload.get("instrument") or "NIFTY 50").strip().upper()
    gen_at = str(payload.get("generated_at") or "").strip() or None
    out: List[RecommendationSnapshotInput] = []
    for raw in recs:
        if not isinstance(raw, Mapping):
            continue
        horizon = str(raw.get("horizon") or "UNSPECIFIED").strip().upper()
        decision = _normalize_decision(raw.get("decision"))
        strategy_ver = raw.get("strategy_version") or payload.get("strategy_version")
        indicators: Dict[str, Any] = {}
        if raw.get("technical_reasons") is not None:
            indicators["technical_reasons"] = list(raw.get("technical_reasons") or [])
        if raw.get("multi_timeframe") is not None:
            indicators["multi_timeframe"] = raw.get("multi_timeframe")
        if raw.get("volume_participation") is not None:
            indicators["volume_participation"] = raw.get("volume_participation")

        missing_ev = [str(x) for x in (raw.get("missing_evidence") or []) if str(x).strip()]
        out.append(
            RecommendationSnapshotInput(
                symbol=str(raw.get("instrument") or instrument).strip().upper(),
                instrument_type="INDEX",
                horizon=horizon,
                decision=decision,
                data_as_of=str(raw.get("latest_timestamp") or "").strip() or None,
                strategy_version=str(strategy_ver).strip() if strategy_ver else None,
                market_regime=str(raw.get("market_regime") or payload.get("market_regime") or "").strip() or None,
                data_source=str(raw.get("source_provenance") or "").strip() or None,
                data_freshness=str(raw.get("data_freshness") or "").strip() or None,
                reference_price=None,
                entry_condition=str(raw.get("entry_condition") or "").strip() or None,
                invalidation_condition=str(raw.get("invalidation_condition") or "").strip() or None,
                structural_levels=dict(raw["structural_levels"]) if isinstance(raw.get("structural_levels"), Mapping) else None,
                indicators=indicators or None,
                ranking=dict(raw["ranking"]) if isinstance(raw.get("ranking"), Mapping) else None,
                progression=None,
                decision_rationale=str(raw.get("qualification_explanation") or "").strip() or None,
                missing_evidence=missing_ev or None,
                original_payload=dict(raw),
                generated_at=gen_at,
            )
        )
    return out


def adapt_equity_recommendations(payload: Mapping[str, Any]) -> List[RecommendationSnapshotInput]:
    """Convert `/api/recommendations/equities` payload (BUY, WATCH, NO_TRADE) into snapshot inputs."""
    gen_at = str(payload.get("generated_at") or "").strip() or None
    top_regime = str(payload.get("market_regime") or "").strip() or None
    top_source = str(payload.get("data_source") or "").strip() or None
    top_fresh = str(payload.get("data_freshness") or "").strip() or None
    top_date = str(payload.get("session_date") or "").strip() or None
    top_ver = payload.get("strategy_version") or payload.get("scoring_version")

    items: List[Mapping[str, Any]] = []
    for key in ("buy_candidates", "watch_candidates", "rejected_samples"):
        seq = payload.get(key)
        if isinstance(seq, Sequence) and not isinstance(seq, (str, bytes)):
            for item in seq:
                if isinstance(item, Mapping):
                    items.append(item)

    out: List[RecommendationSnapshotInput] = []
    for raw in items:
        sym = str(raw.get("symbol") or "").strip().upper()
        if not sym:
            continue
        decision = _normalize_decision(raw.get("decision"))
        swing_dt = (raw.get("decision_timing") or {}).get("swing") if isinstance(raw.get("decision_timing"), Mapping) else None
        entry_conds = swing_dt.get("next_upgrade_requirements") if isinstance(swing_dt, Mapping) else None
        inval_conds = swing_dt.get("invalidation_conditions") if isinstance(swing_dt, Mapping) else None

        entry_str = "; ".join(str(x) for x in entry_conds) if isinstance(entry_conds, Sequence) and not isinstance(entry_conds, (str, bytes)) and len(entry_conds) > 0 else None
        inval_str = "; ".join(str(x) for x in inval_conds) if isinstance(inval_conds, Sequence) and not isinstance(inval_conds, (str, bytes)) and len(inval_conds) > 0 else None

        rank_obj = raw.get("opportunity_ranking") if isinstance(raw.get("opportunity_ranking"), Mapping) else (
            raw.get("ranking") if isinstance(raw.get("ranking"), Mapping) else None
        )
        prog_obj = raw.get("setup_progression") if isinstance(raw.get("setup_progression"), Mapping) else None
        ind_obj = raw.get("indicator_evidence") if isinstance(raw.get("indicator_evidence"), Mapping) else None
        struct_obj = raw.get("structural_levels") if isinstance(raw.get("structural_levels"), Mapping) else None
        missing_ev = [str(x) for x in (raw.get("missing_evidence") or []) if str(x).strip()]
        ref_px = _safe_finite_float(raw.get("last_eod_close"))
        if ref_px is None and isinstance(raw.get("price_provenance"), Mapping):
            ref_px = _safe_finite_float(raw["price_provenance"].get("price"))

        ver = raw.get("strategy_version") or top_ver
        out.append(
            RecommendationSnapshotInput(
                symbol=sym,
                instrument_type="EQUITY",
                horizon="SWING",
                decision=decision,
                data_as_of=str(raw.get("observation_date") or top_date or "").strip() or None,
                strategy_version=str(ver).strip() if ver else None,
                market_regime=str(raw.get("market_regime") or top_regime or "").strip() or None,
                data_source=str(raw.get("data_source") or top_source or "").strip() or None,
                data_freshness=str(raw.get("data_freshness") or top_fresh or "").strip() or None,
                reference_price=ref_px,
                entry_condition=entry_str,
                invalidation_condition=inval_str,
                structural_levels=dict(struct_obj) if struct_obj is not None else None,
                indicators=dict(ind_obj) if ind_obj is not None else None,
                ranking=dict(rank_obj) if rank_obj is not None else None,
                progression=dict(prog_obj) if prog_obj is not None else None,
                decision_rationale=str(raw.get("explanation") or "").strip() or None,
                missing_evidence=missing_ev or None,
                original_payload=dict(raw),
                generated_at=gen_at,
            )
        )
    return out


def adapt_scan_veto_records(payload: Mapping[str, Any]) -> List[RecommendationSnapshotInput]:
    """Convert `/api/scan` `avoid_or_vetoed` records into VETO snapshot inputs."""
    vetoed = payload.get("avoid_or_vetoed")
    if not isinstance(vetoed, Sequence) or isinstance(vetoed, (str, bytes)):
        return []

    data_source = str(payload.get("data_source") or "").strip() or None
    data_fresh = str(payload.get("data_status") or "").strip() or None
    as_of = str(payload.get("server_time") or "").strip() or None
    regime = str(payload.get("market_sentiment") or "").strip() or None

    out: List[RecommendationSnapshotInput] = []
    for raw in vetoed:
        if not isinstance(raw, Mapping):
            continue
        sym = str(raw.get("symbol") or "").strip().upper()
        if not sym:
            continue
        reasons = [str(r) for r in (raw.get("veto_reasons") or []) if str(r).strip()]
        out.append(
            RecommendationSnapshotInput(
                symbol=sym,
                instrument_type="EQUITY",
                horizon="SCAN_VETO",
                decision="VETO",
                data_as_of=as_of,
                strategy_version=None,
                market_regime=regime,
                data_source=data_source,
                data_freshness=data_fresh,
                reference_price=_safe_finite_float(raw.get("cmp")),
                entry_condition=None,
                invalidation_condition=None,
                structural_levels=None,
                indicators=None,
                ranking=None,
                progression=None,
                decision_rationale="; ".join(reasons) if reasons else "Blocked by Gatekeeper rules.",
                missing_evidence=None,
                original_payload=dict(raw),
                generated_at=as_of,
            )
        )
    return out


class RecommendationJournal:
    """Thread-safe, append-only SQLite recommendation snapshot journal."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._init_error: Optional[str] = None
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._initialize_schema()
        except Exception as exc:
            self._init_error = str(exc)
            logger.error("Failed to initialize recommendation journal at %s: %s", self.db_path, exc)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _initialize_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version INTEGER PRIMARY KEY,
                        applied_at TEXT NOT NULL
                    );
                    """
                )
                row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations;").fetchone()
                current = int(row["v"]) if row and row["v"] is not None else 0
                if current < 1:
                    ddl_statements = (
                        """
                        CREATE TABLE IF NOT EXISTS recommendation_batches (
                            batch_id TEXT PRIMARY KEY,
                            source_type TEXT NOT NULL,
                            created_at TEXT NOT NULL,
                            expected_count INTEGER NOT NULL,
                            persisted_count INTEGER NOT NULL,
                            deduplicated_count INTEGER NOT NULL,
                            failed_count INTEGER NOT NULL,
                            status TEXT NOT NULL,
                            error_message TEXT
                        );
                        """,
                        """
                        CREATE TABLE IF NOT EXISTS recommendation_snapshots (
                            recommendation_id TEXT PRIMARY KEY,
                            batch_id TEXT NOT NULL REFERENCES recommendation_batches(batch_id),
                            symbol TEXT NOT NULL,
                            instrument_type TEXT NOT NULL,
                            horizon TEXT NOT NULL,
                            decision TEXT NOT NULL,
                            generated_at TEXT NOT NULL,
                            data_as_of TEXT,
                            strategy_version TEXT,
                            market_regime TEXT,
                            data_source TEXT,
                            data_freshness TEXT,
                            reference_price REAL,
                            entry_condition TEXT,
                            invalidation_condition TEXT,
                            structural_levels_json TEXT,
                            indicators_json TEXT,
                            ranking_json TEXT,
                            progression_json TEXT,
                            decision_rationale TEXT,
                            missing_evidence_json TEXT,
                            original_payload_json TEXT NOT NULL,
                            content_fingerprint TEXT NOT NULL
                        );
                        """,
                        "CREATE UNIQUE INDEX IF NOT EXISTS idx_snapshots_dedup ON recommendation_snapshots(content_fingerprint);",
                        "CREATE INDEX IF NOT EXISTS idx_snapshots_symbol ON recommendation_snapshots(symbol);",
                        "CREATE INDEX IF NOT EXISTS idx_snapshots_decision ON recommendation_snapshots(decision);",
                        "CREATE INDEX IF NOT EXISTS idx_snapshots_horizon ON recommendation_snapshots(horizon);",
                        "CREATE INDEX IF NOT EXISTS idx_snapshots_generated_at ON recommendation_snapshots(generated_at);",
                        "CREATE INDEX IF NOT EXISTS idx_snapshots_data_as_of ON recommendation_snapshots(data_as_of);",
                        """
                        CREATE TRIGGER IF NOT EXISTS trg_snapshots_no_update
                            BEFORE UPDATE ON recommendation_snapshots
                            BEGIN
                                SELECT RAISE(ABORT, 'recommendation_snapshots is append-only');
                            END;
                        """,
                        """
                        CREATE TRIGGER IF NOT EXISTS trg_snapshots_no_delete
                            BEFORE DELETE ON recommendation_snapshots
                            BEGIN
                                SELECT RAISE(ABORT, 'recommendation_snapshots is append-only');
                            END;
                        """,
                    )
                    for stmt in ddl_statements:
                        conn.execute(stmt)
                    conn.execute(
                        "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?);",
                        (1, _utc_now_iso()),
                    )
                    current = 1
                if current < 2:
                    v2_statements = (
                        "ALTER TABLE recommendation_batches ADD COLUMN generation_event_id TEXT;",
                        "ALTER TABLE recommendation_batches ADD COLUMN event_source TEXT;",
                        "ALTER TABLE recommendation_batches ADD COLUMN category_coverage_json TEXT;",
                        "CREATE INDEX IF NOT EXISTS idx_batches_event_id ON recommendation_batches(generation_event_id);",
                    )
                    for stmt in v2_statements:
                        conn.execute(stmt)
                    conn.execute(
                        "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?);",
                        (2, _utc_now_iso()),
                    )
                    current = 2
                if current < 3:
                    v3_statements = (
                        """
                        CREATE TABLE IF NOT EXISTS recommendation_outcomes (
                            outcome_id TEXT PRIMARY KEY,
                            recommendation_id TEXT NOT NULL REFERENCES recommendation_snapshots(recommendation_id),
                            horizon TEXT NOT NULL,
                            evaluator_version TEXT NOT NULL,
                            evaluation_revision INTEGER NOT NULL,
                            market_data_source TEXT NOT NULL,
                            market_data_watermark TEXT NOT NULL DEFAULT '',
                            market_data_fingerprint TEXT NOT NULL,
                            evaluated_at_utc TEXT NOT NULL,
                            eligibility_status TEXT NOT NULL,
                            exclusion_reason TEXT,
                            actionable_start_date TEXT,
                            forward_sessions_available INTEGER NOT NULL,
                            forward_return_pct REAL,
                            mfe_pct REAL,
                            mae_pct REAL,
                            outcome_classification TEXT NOT NULL,
                            evaluation_metadata_json TEXT NOT NULL
                        );
                        """,
                        "CREATE UNIQUE INDEX IF NOT EXISTS idx_outcomes_idempotent ON recommendation_outcomes(recommendation_id, horizon, evaluator_version, market_data_watermark, market_data_fingerprint);",
                        "CREATE INDEX IF NOT EXISTS idx_outcomes_rec_id ON recommendation_outcomes(recommendation_id);",
                        "CREATE INDEX IF NOT EXISTS idx_outcomes_horizon ON recommendation_outcomes(horizon);",
                        "CREATE INDEX IF NOT EXISTS idx_outcomes_eligibility ON recommendation_outcomes(eligibility_status);",
                        "CREATE INDEX IF NOT EXISTS idx_outcomes_evaluated_at ON recommendation_outcomes(evaluated_at_utc);",
                        """
                        CREATE TRIGGER IF NOT EXISTS trg_outcomes_no_update
                            BEFORE UPDATE ON recommendation_outcomes
                            BEGIN
                                SELECT RAISE(ABORT, 'recommendation_outcomes is append-only');
                            END;
                        """,
                        """
                        CREATE TRIGGER IF NOT EXISTS trg_outcomes_no_delete
                            BEFORE DELETE ON recommendation_outcomes
                            BEGIN
                                SELECT RAISE(ABORT, 'recommendation_outcomes is append-only');
                            END;
                        """,
                    )
                    for stmt in v3_statements:
                        conn.execute(stmt)
                    conn.execute(
                        "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?);",
                        (3, _utc_now_iso()),
                    )
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

    def get_schema_version(self) -> int:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT MAX(version) AS v FROM schema_migrations;").fetchone()
                return int(row["v"]) if row and row["v"] is not None else 0
            finally:
                conn.close()

    def capture_batch(
        self,
        *,
        source_type: str,
        snapshots: Sequence[RecommendationSnapshotInput],
        batch_id: Optional[str] = None,
        generation_event_id: Optional[str] = None,
        event_source: Optional[str] = None,
        category_coverage: Optional[Dict[str, Any]] = None,
    ) -> BatchCaptureResult:
        """Persist a batch of recommendation snapshots transactionally and idempotently."""
        bid = batch_id or f"batch_{uuid.uuid4().hex[:16]}"
        ev_id = generation_event_id or f"evt_{uuid.uuid4().hex[:12]}"
        ev_src = event_source or "MANUAL_CAPTURE"
        expected = len(snapshots)
        now_iso = _utc_now_iso()

        if expected == 0:
            with self._lock:
                conn: Optional[sqlite3.Connection] = None
                try:
                    conn = self._connect()
                    conn.execute("BEGIN IMMEDIATE;")
                    conn.execute(
                        """
                        INSERT INTO recommendation_batches(
                            batch_id, source_type, created_at, expected_count,
                            persisted_count, deduplicated_count, failed_count, status,
                            error_message, generation_event_id, event_source, category_coverage_json
                        ) VALUES (?, ?, ?, 0, 0, 0, 0, 'NO_RECOMMENDATIONS', NULL, ?, ?, ?);
                        """,
                        (bid, source_type, now_iso, ev_id, ev_src, _opt_json(category_coverage)),
                    )
                    conn.execute("COMMIT;")
                except Exception as exc:
                    if conn is not None:
                        try:
                            conn.execute("ROLLBACK;")
                        except Exception:
                            pass
                    return BatchCaptureResult(
                        ok=False,
                        batch_id=bid,
                        source_type=source_type,
                        generation_event_id=ev_id,
                        event_source=ev_src,
                        expected_count=0,
                        persisted_count=0,
                        deduplicated_count=0,
                        failed_count=0,
                        status="FAILED",
                        recommendation_ids=(),
                        category_coverage=category_coverage,
                        error=str(exc),
                    )
                finally:
                    if conn is not None:
                        conn.close()
            return BatchCaptureResult(
                ok=True,
                batch_id=bid,
                source_type=source_type,
                generation_event_id=ev_id,
                event_source=ev_src,
                expected_count=0,
                persisted_count=0,
                deduplicated_count=0,
                failed_count=0,
                status="NO_RECOMMENDATIONS",
                recommendation_ids=(),
                category_coverage=category_coverage,
                error=None,
            )

        with self._lock:
            conn = None
            try:
                conn = self._connect()
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    INSERT INTO recommendation_batches(
                        batch_id, source_type, created_at, expected_count,
                        persisted_count, deduplicated_count, failed_count, status,
                        error_message, generation_event_id, event_source, category_coverage_json
                    ) VALUES (?, ?, ?, ?, 0, 0, 0, 'PENDING', NULL, ?, ?, ?);
                    """,
                    (bid, source_type, now_iso, expected, ev_id, ev_src, _opt_json(category_coverage)),
                )

                persisted = 0
                deduplicated = 0
                rec_ids: List[str] = []

                for snap in snapshots:
                    fp = snap.content_fingerprint()
                    existing = conn.execute(
                        "SELECT recommendation_id FROM recommendation_snapshots WHERE content_fingerprint = ?;",
                        (fp,),
                    ).fetchone()
                    if existing is not None:
                        deduplicated += 1
                        rec_ids.append(str(existing["recommendation_id"]))
                        continue

                    rec_id = f"rec_{uuid.uuid4().hex[:16]}"
                    gen_at = snap.generated_at or now_iso
                    conn.execute(
                        """
                        INSERT INTO recommendation_snapshots(
                            recommendation_id, batch_id, symbol, instrument_type, horizon, decision,
                            generated_at, data_as_of, strategy_version, market_regime, data_source,
                            data_freshness, reference_price, entry_condition, invalidation_condition,
                            structural_levels_json, indicators_json, ranking_json, progression_json,
                            decision_rationale, missing_evidence_json, original_payload_json,
                            content_fingerprint
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            rec_id,
                            bid,
                            snap.symbol,
                            snap.instrument_type,
                            snap.horizon,
                            snap.decision,
                            gen_at,
                            snap.data_as_of,
                            snap.strategy_version,
                            snap.market_regime,
                            snap.data_source,
                            snap.data_freshness,
                            snap.reference_price,
                            snap.entry_condition,
                            snap.invalidation_condition,
                            _opt_json(snap.structural_levels),
                            _opt_json(snap.indicators),
                            _opt_json(snap.ranking),
                            _opt_json(snap.progression),
                            snap.decision_rationale,
                            _opt_json(snap.missing_evidence),
                            _canonical_json(snap.original_payload),
                            fp,
                        ),
                    )
                    persisted += 1
                    rec_ids.append(rec_id)

                batch_status = "COMPLETE" if (persisted + deduplicated) == expected else "PARTIAL"
                conn.execute(
                    """
                    UPDATE recommendation_batches
                    SET persisted_count = ?, deduplicated_count = ?, failed_count = 0, status = ?
                    WHERE batch_id = ?;
                    """,
                    (persisted, deduplicated, batch_status, bid),
                )
                conn.execute("COMMIT;")
                return BatchCaptureResult(
                    ok=True,
                    batch_id=bid,
                    source_type=source_type,
                    generation_event_id=ev_id,
                    event_source=ev_src,
                    expected_count=expected,
                    persisted_count=persisted,
                    deduplicated_count=deduplicated,
                    failed_count=0,
                    status=batch_status,
                    recommendation_ids=tuple(rec_ids),
                    category_coverage=category_coverage,
                    error=None,
                )
            except Exception as exc:
                if conn is not None:
                    try:
                        conn.execute("ROLLBACK;")
                    except Exception:
                        pass
                logger.error("Recommendation batch capture failed (batch_id=%s): %s", bid, exc)
                return BatchCaptureResult(
                    ok=False,
                    batch_id=bid,
                    source_type=source_type,
                    generation_event_id=ev_id,
                    event_source=ev_src,
                    expected_count=expected,
                    persisted_count=0,
                    deduplicated_count=0,
                    failed_count=expected,
                    status="FAILED",
                    recommendation_ids=(),
                    category_coverage=category_coverage,
                    error=str(exc),
                )
            finally:
                if conn is not None:
                    conn.close()

    def _row_to_dict(self, row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "recommendation_id": row["recommendation_id"],
            "batch_id": row["batch_id"],
            "symbol": row["symbol"],
            "instrument_type": row["instrument_type"],
            "horizon": row["horizon"],
            "decision": row["decision"],
            "generated_at": row["generated_at"],
            "data_as_of": row["data_as_of"],
            "strategy_version": row["strategy_version"],
            "market_regime": row["market_regime"],
            "data_source": row["data_source"],
            "data_freshness": row["data_freshness"],
            "reference_price": row["reference_price"],
            "entry_condition": row["entry_condition"],
            "invalidation_condition": row["invalidation_condition"],
            "structural_levels": _decode_json_field(row["structural_levels_json"]),
            "indicators": _decode_json_field(row["indicators_json"]),
            "ranking": _decode_json_field(row["ranking_json"]),
            "progression": _decode_json_field(row["progression_json"]),
            "decision_rationale": row["decision_rationale"],
            "missing_evidence": _decode_json_field(row["missing_evidence_json"]),
            "original_payload": _decode_json_field(row["original_payload_json"]),
            "content_fingerprint": row["content_fingerprint"],
        }

    def get_snapshot(self, recommendation_id: str) -> Optional[Dict[str, Any]]:
        rid = str(recommendation_id or "").strip()
        if not rid:
            return None
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM recommendation_snapshots WHERE recommendation_id = ?;",
                    (rid,),
                ).fetchone()
                return self._row_to_dict(row) if row is not None else None
            finally:
                conn.close()

    def query_snapshots(
        self,
        *,
        recommendation_id: Optional[str] = None,
        symbol: Optional[str] = None,
        decision: Optional[str] = None,
        horizon: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        lim = max(1, min(100, int(limit)))
        off = max(0, int(offset))

        clauses: List[str] = []
        params: List[Any] = []
        if recommendation_id:
            clauses.append("recommendation_id = ?")
            params.append(recommendation_id.strip())
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol.strip().upper())
        if decision:
            clauses.append("decision = ?")
            params.append(decision.strip().upper())
        if horizon:
            clauses.append("horizon = ?")
            params.append(horizon.strip().upper())
        if date_from:
            clauses.append("COALESCE(data_as_of, substr(generated_at, 1, 10)) >= ?")
            params.append(date_from.strip())
        if date_to:
            clauses.append("COALESCE(data_as_of, substr(generated_at, 1, 10)) <= ?")
            params.append(date_to.strip())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self._lock:
            conn = self._connect()
            try:
                total_row = conn.execute(
                    f"SELECT COUNT(*) AS cnt FROM recommendation_snapshots {where_sql};",
                    tuple(params),
                ).fetchone()
                total = int(total_row["cnt"]) if total_row else 0

                rows = conn.execute(
                    f"""
                    SELECT * FROM recommendation_snapshots
                    {where_sql}
                    ORDER BY generated_at DESC, rowid DESC
                    LIMIT ? OFFSET ?;
                    """,
                    (*params, lim, off),
                ).fetchall()
                items = [self._row_to_dict(r) for r in rows]
                return {
                    "total": total,
                    "returned": len(items),
                    "limit": lim,
                    "offset": off,
                    "has_next": (off + len(items)) < total,
                    "schema_version": self.get_schema_version(),
                    "snapshots": items,
                }
            finally:
                conn.close()

    def get_coverage_report(self, *, state_dir: Optional[Path] = None) -> Dict[str, Any]:
        """Return separated event_accounting, snapshot_capture, and evaluation_eligibility."""
        with self._lock:
            conn = self._connect()
            try:
                latest_batch = conn.execute(
                    """
                    SELECT * FROM recommendation_batches
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT 1;
                    """
                ).fetchone()
                total_snaps_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM recommendation_snapshots;"
                ).fetchone()
                total_snapshots = int(total_snaps_row["cnt"]) if total_snaps_row else 0
                decision_rows = conn.execute(
                    "SELECT decision, COUNT(*) AS cnt FROM recommendation_snapshots GROUP BY decision;"
                ).fetchall()
                by_decision = {str(r["decision"]): int(r["cnt"]) for r in decision_rows}
            finally:
                conn.close()

        intraday_avail = assess_intraday_data_availability(state_dir) if state_dir is not None else {
            "status": "UNAVAILABLE",
            "reason": "state_dir not provided",
        }
        strat_ver_avail = {
            "NIFTY_INTRADAY": STRATEGY_VERSION_UNAVAILABLE,
            "NIFTY_SWING": STRATEGY_VERSION_UNAVAILABLE,
            "EQUITY": STRATEGY_VERSION_UNAVAILABLE,
        }

        if latest_batch is None:
            return {
                "has_captures": False,
                "latest_batch_id": None,
                "latest_captured_at": None,
                "batch_status": "NOT_EMITTED",
                "generation_event_id": None,
                "event_source": None,
                "total_snapshots_in_journal": total_snapshots,
                "expected_count": 0,
                "persisted_count": 0,
                "deduplicated_count": 0,
                "failed_count": 0,
                "category_coverage": None,
                "event_accounting": {
                    "status": "UNAVAILABLE",
                    "expected_total": 0,
                    "accounted_total": 0,
                    "not_emitted_categories": ["ALL"],
                    "unavailable_categories": [],
                },
                "snapshot_capture": {
                    "status": "NO_RECOMMENDATIONS",
                    "expected": 0,
                    "eligible": 0,
                    "persisted": 0,
                    "deduplicated": 0,
                    "failed": 0,
                    "excluded": 0,
                    "reconciles": True,
                },
                "evaluation_eligibility": {
                    "status": "DATA_UNAVAILABLE",
                    "evaluable_trade_candidates": 0,
                    "non_evaluable_no_trade_or_unavailable": 0,
                    "intraday_status": intraday_avail.get("status"),
                    "eod_swing_status": "DATA_UNAVAILABLE",
                    "note": "Diagnostic only; outcome evaluation is not implemented in Phase 1.2.",
                },
                "strategy_version_availability": strat_ver_avail,
                "intraday_data_availability": intraday_avail,
                "warnings": ["No recommendation capture batches have been recorded yet."],
            }

        cat_cov = _decode_json_field(latest_batch["category_coverage_json"])
        warnings: List[str] = []
        sampled_cats: List[str] = []
        not_emitted_cats: List[str] = []
        unavail_cats: List[str] = []
        excluded_total = 0
        eligible_total = 0
        known_expected_total = 0
        has_unknown_expected = False

        if isinstance(cat_cov, dict):
            for cname, cinfo in cat_cov.items():
                if not isinstance(cinfo, dict):
                    continue
                comp = str(cinfo.get("coverage_completeness") or "")
                if comp == "SAMPLED_COVERAGE":
                    sampled_cats.append(cname)
                    warnings.append(
                        f"{cname} is SAMPLED_COVERAGE ({cinfo.get('eligible_count')} captured of {cinfo.get('expected_count')} total)."
                    )
                if comp == "NOT_EMITTED":
                    not_emitted_cats.append(cname)
                if comp == "UNAVAILABLE":
                    unavail_cats.append(cname)
                excluded_total += int(cinfo.get("excluded_count") or 0)
                eligible_total += int(cinfo.get("eligible_count") or 0)
                exp_val = cinfo.get("expected_count")
                if isinstance(exp_val, int):
                    known_expected_total += exp_val
                else:
                    has_unknown_expected = True

        if intraday_avail.get("status") != "AVAILABLE":
            warnings.append(f"Intraday persisted data status: {intraday_avail.get('status')}.")

        persisted = int(latest_batch["persisted_count"] or 0)
        deduplicated = int(latest_batch["deduplicated_count"] or 0)
        failed = int(latest_batch["failed_count"] or 0)
        batch_status = str(latest_batch["status"] or "UNKNOWN")

        # 1. Event accounting completeness
        if batch_status == "FAILED":
            event_acc_status = "FAILED"
        elif failed > 0 or unavail_cats:
            event_acc_status = "PARTIAL" if (persisted + deduplicated) > 0 else "UNAVAILABLE"
        elif batch_status == "NO_RECOMMENDATIONS":
            event_acc_status = "NO_RECOMMENDATIONS"
        else:
            event_acc_status = "COMPLETE"

        # 2. Snapshot capture completeness
        if batch_status == "FAILED" or failed > 0:
            snap_cap_status = "FAILED" if (persisted + deduplicated) == 0 else "PARTIAL"
        elif sampled_cats:
            snap_cap_status = "SAMPLED_COVERAGE"
        elif (persisted + deduplicated) == 0:
            snap_cap_status = "NO_RECOMMENDATIONS"
        else:
            snap_cap_status = "COMPLETE"

        reconciles = (
            failed == 0
            and (persisted + deduplicated) == int(latest_batch["expected_count"] or 0)
            and (not isinstance(cat_cov, dict) or (persisted + deduplicated) == eligible_total)
        )

        # 3. Evaluation eligibility (diagnostic only)
        evaluable_cnt = sum(by_decision.get(d, 0) for d in ("BUY", "SELL", "WATCH"))
        non_eval_cnt = sum(
            by_decision.get(d, 0)
            for d in ("NO_TRADE", "VETO", "INSUFFICIENT_DATA", "INSUFFICIENT_HISTORY", "UNAVAILABLE")
        )
        eod_swing_status = "PENDING_FUTURE_SESSIONS" if total_snapshots > 0 else "DATA_UNAVAILABLE"
        eval_overall = (
            "PENDING_FUTURE_SESSIONS"
            if evaluable_cnt > 0
            else ("NOT_APPLICABLE" if non_eval_cnt > 0 else "DATA_UNAVAILABLE")
        )

        return {
            "has_captures": True,
            "latest_batch_id": latest_batch["batch_id"],
            "latest_captured_at": latest_batch["created_at"],
            "batch_status": batch_status,
            "generation_event_id": latest_batch["generation_event_id"],
            "event_source": latest_batch["event_source"],
            "total_snapshots_in_journal": total_snapshots,
            "expected_count": latest_batch["expected_count"],
            "persisted_count": persisted,
            "deduplicated_count": deduplicated,
            "failed_count": failed,
            "category_coverage": cat_cov,
            "event_accounting": {
                "status": event_acc_status,
                "expected_total": known_expected_total if not has_unknown_expected else None,
                "accounted_total": persisted + deduplicated,
                "not_emitted_categories": not_emitted_cats,
                "unavailable_categories": unavail_cats,
            },
            "snapshot_capture": {
                "status": snap_cap_status,
                "expected": latest_batch["expected_count"],
                "eligible": eligible_total if isinstance(cat_cov, dict) else latest_batch["expected_count"],
                "persisted": persisted,
                "deduplicated": deduplicated,
                "failed": failed,
                "excluded": excluded_total,
                "sampled_categories": sampled_cats,
                "reconciles": reconciles,
            },
            "evaluation_eligibility": {
                "status": eval_overall,
                "evaluable_trade_candidates": evaluable_cnt,
                "non_evaluable_no_trade_or_unavailable": non_eval_cnt,
                "intraday_status": intraday_avail.get("status"),
                "eod_swing_status": eod_swing_status,
                "note": "Diagnostic only; outcome evaluation is not implemented in Phase 1.2.",
            },
            "strategy_version_availability": strat_ver_avail,
            "intraday_data_availability": intraday_avail,
            "warnings": warnings,
        }

    def record_outcomes_batch(self, outcomes: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        """Append immutable outcome evaluations idempotently with deterministic revisioning."""
        persisted = 0
        deduplicated = 0
        failed = 0
        outcome_ids: List[str] = []

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                for item in outcomes:
                    rec_id = str(item.get("recommendation_id") or "").strip()
                    horizon = str(item.get("horizon") or "").strip().upper()
                    eval_ver = str(item.get("evaluator_version") or "").strip()
                    wm = str(item.get("market_data_watermark") or "")
                    fp = str(item.get("market_data_fingerprint") or "")
                    if not rec_id or not horizon or not eval_ver:
                        failed += 1
                        continue
                    existing = conn.execute(
                        """
                        SELECT outcome_id FROM recommendation_outcomes
                        WHERE recommendation_id = ? AND horizon = ? AND evaluator_version = ?
                          AND market_data_watermark = ? AND market_data_fingerprint = ?;
                        """,
                        (rec_id, horizon, eval_ver, wm, fp),
                    ).fetchone()
                    if existing is not None:
                        deduplicated += 1
                        outcome_ids.append(str(existing["outcome_id"]))
                        continue

                    rev_row = conn.execute(
                        """
                        SELECT COALESCE(MAX(evaluation_revision), 0) AS max_rev
                        FROM recommendation_outcomes
                        WHERE recommendation_id = ? AND horizon = ? AND evaluator_version = ?;
                        """,
                        (rec_id, horizon, eval_ver),
                    ).fetchone()
                    next_rev = int(rev_row["max_rev"]) + 1 if rev_row is not None else 1
                    oid = str(item.get("outcome_id") or f"out_{uuid.uuid4().hex[:16]}")
                    try:
                        conn.execute(
                            """
                            INSERT INTO recommendation_outcomes(
                                outcome_id, recommendation_id, horizon, evaluator_version,
                                evaluation_revision, market_data_source, market_data_watermark,
                                market_data_fingerprint, evaluated_at_utc, eligibility_status,
                                exclusion_reason, actionable_start_date, forward_sessions_available,
                                forward_return_pct, mfe_pct, mae_pct, outcome_classification,
                                evaluation_metadata_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                            """,
                            (
                                oid,
                                rec_id,
                                horizon,
                                eval_ver,
                                next_rev,
                                str(item.get("market_data_source") or "PUBLIC_NSE_EOD"),
                                wm,
                                fp,
                                str(item.get("evaluated_at_utc") or _utc_now_iso()),
                                str(item.get("eligibility_status") or "NOT_EVALUABLE"),
                                item.get("exclusion_reason"),
                                item.get("actionable_start_date"),
                                int(item.get("forward_sessions_available") or 0),
                                _safe_finite_float(item.get("forward_return_pct")),
                                _safe_finite_float(item.get("mfe_pct")),
                                _safe_finite_float(item.get("mae_pct")),
                                str(item.get("outcome_classification") or "NOT_EVALUABLE"),
                                _canonical_json(item.get("evaluation_metadata") or {}),
                            ),
                        )
                        persisted += 1
                        outcome_ids.append(oid)
                    except sqlite3.IntegrityError:
                        failed += 1
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

        return {
            "ok": failed == 0,
            "attempted_count": len(outcomes),
            "persisted_count": persisted,
            "deduplicated_count": deduplicated,
            "failed_count": failed,
            "outcome_ids": outcome_ids,
        }

    def query_outcomes(
        self,
        *,
        batch_id: Optional[str] = None,
        recommendation_id: Optional[str] = None,
        horizon: Optional[str] = None,
        eligibility_status: Optional[str] = None,
        decision: Optional[str] = None,
        latest_revision_only: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        """Query immutable recommendation outcomes joined with snapshot context (read-only)."""
        where: List[str] = []
        params: List[Any] = []
        if batch_id:
            where.append("s.batch_id = ?")
            params.append(batch_id.strip())
        if recommendation_id:
            where.append("o.recommendation_id = ?")
            params.append(recommendation_id.strip())
        if horizon:
            where.append("o.horizon = ?")
            params.append(horizon.strip().upper())
        if eligibility_status:
            where.append("o.eligibility_status = ?")
            params.append(eligibility_status.strip().upper())
        if decision:
            where.append("s.decision = ?")
            params.append(decision.strip().upper())
        if latest_revision_only:
            where.append(
                "o.evaluation_revision = ("
                "SELECT MAX(o2.evaluation_revision) FROM recommendation_outcomes o2 "
                "WHERE o2.recommendation_id = o.recommendation_id "
                "AND o2.horizon = o.horizon AND o2.evaluator_version = o.evaluator_version)"
            )

        where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        with self._lock:
            conn = self._connect()
            try:
                total_row = conn.execute(
                    f"""
                    SELECT COUNT(*) AS cnt
                    FROM recommendation_outcomes o
                    JOIN recommendation_snapshots s ON s.recommendation_id = o.recommendation_id
                    {where_sql};
                    """,
                    params,
                ).fetchone()
                total = int(total_row["cnt"]) if total_row else 0
                rows = conn.execute(
                    f"""
                    SELECT o.*, s.batch_id, s.symbol, s.instrument_type, s.horizon AS snapshot_horizon,
                           s.decision, s.data_as_of, s.generated_at
                    FROM recommendation_outcomes o
                    JOIN recommendation_snapshots s ON s.recommendation_id = o.recommendation_id
                    {where_sql}
                    ORDER BY o.evaluated_at_utc DESC, o.outcome_id ASC
                    LIMIT ? OFFSET ?;
                    """,
                    [*params, int(limit), int(offset)],
                ).fetchall()
            finally:
                conn.close()

        items: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["evaluation_metadata"] = _decode_json_field(d.pop("evaluation_metadata_json", None)) or {}
            items.append(d)

        return {
            "total": total,
            "returned": len(items),
            "limit": int(limit),
            "offset": int(offset),
            "has_next": (int(offset) + len(items)) < total,
            "schema_version": self.get_schema_version(),
            "outcomes": items,
        }

    def get_outcome_coverage(
        self,
        *,
        batch_id: Optional[str] = None,
        data_root: Optional[Path] = None,
        archive_source: str = "candidate_34",
    ) -> Dict[str, Any]:
        """Return read-only snapshot-level and horizon-level coverage reconciling snapshots and outcomes."""
        from backend.app.core.recommendation_outcomes import compute_snapshot_level_coverage

        return compute_snapshot_level_coverage(
            journal=self,
            batch_id=batch_id,
            data_root=data_root,
            archive_source=archive_source,
        )


def build_capture_coverage_accounting(
    *,
    nifty_payload: Optional[Mapping[str, Any]],
    equity_payload: Optional[Mapping[str, Any]],
    scan_payload: Optional[Mapping[str, Any]],
) -> Dict[str, Any]:
    """Build explicit per-category coverage accounting without fabricating expected counts."""
    categories: Dict[str, Dict[str, Any]] = {}

    # 1. NIFTY Intraday & Swing
    nifty_recs = (nifty_payload or {}).get("recommendations") or []
    by_hz = {
        str(r.get("horizon") or "").upper(): r
        for r in nifty_recs
        if isinstance(r, Mapping)
    }
    for hz_key, cat_name in (("INTRADAY", "NIFTY_INTRADAY"), ("SWING", "NIFTY_SWING")):
        rec = by_hz.get(hz_key)
        if rec is None:
            categories[cat_name] = {
                "expected_count": 1 if nifty_payload is not None else None,
                "expected_count_status": "AVAILABLE" if nifty_payload is not None else EXPECTED_COUNT_UNAVAILABLE,
                "eligible_count": 0,
                "not_emitted_count": 1,
                "unavailable_count": 0,
                "excluded_count": 0,
                "coverage_completeness": "NOT_EMITTED",
                "strategy_version": None,
                "strategy_version_status": STRATEGY_VERSION_UNAVAILABLE,
            }
        else:
            dec = _normalize_decision(rec.get("decision"))
            is_unavail = dec in ("UNAVAILABLE", "INSUFFICIENT_DATA", "INSUFFICIENT_HISTORY")
            ver = rec.get("strategy_version")
            categories[cat_name] = {
                "expected_count": 1,
                "expected_count_status": "AVAILABLE",
                "eligible_count": 1,
                "not_emitted_count": 0,
                "unavailable_count": 1 if is_unavail else 0,
                "excluded_count": 0,
                "coverage_completeness": "COMPLETE",
                "strategy_version": ver if ver else None,
                "strategy_version_status": ver if ver else STRATEGY_VERSION_UNAVAILABLE,
            }

    # 2. NSE Equity BUY / WATCH / NO_TRADE
    eq_status = str((equity_payload or {}).get("status") or "UNAVAILABLE").upper()
    dc = (equity_payload or {}).get("decision_counts") or {}
    for dec_key, list_key, cat_name in (
        ("BUY", "buy_candidates", "EQUITY_BUY"),
        ("WATCH", "watch_candidates", "EQUITY_WATCH"),
        ("NO_TRADE", "rejected_samples", "EQUITY_NO_TRADE"),
    ):
        if equity_payload is None or eq_status == "UNAVAILABLE":
            categories[cat_name] = {
                "expected_count": None,
                "expected_count_status": EXPECTED_COUNT_UNAVAILABLE,
                "eligible_count": 0,
                "not_emitted_count": 0,
                "unavailable_count": 1,
                "excluded_count": 0,
                "coverage_completeness": "UNAVAILABLE",
                "strategy_version": None,
                "strategy_version_status": STRATEGY_VERSION_UNAVAILABLE,
            }
            continue
        items = (equity_payload or {}).get(list_key) or []
        eligible_cnt = len(items) if isinstance(items, Sequence) else 0
        raw_exp = dc.get(dec_key)
        exp_cnt = int(raw_exp) if isinstance(raw_exp, int) and not isinstance(raw_exp, bool) else None
        if exp_cnt is None:
            completeness = "EXPECTED_COUNT_UNAVAILABLE"
        elif eligible_cnt < exp_cnt:
            completeness = "SAMPLED_COVERAGE"
        else:
            completeness = "COMPLETE"
        ver = (equity_payload or {}).get("strategy_version") or (equity_payload or {}).get("scoring_version")
        categories[cat_name] = {
            "expected_count": exp_cnt,
            "expected_count_status": "AVAILABLE" if exp_cnt is not None else EXPECTED_COUNT_UNAVAILABLE,
            "eligible_count": eligible_cnt,
            "not_emitted_count": 0,
            "unavailable_count": 0,
            "excluded_count": max(0, (exp_cnt - eligible_cnt)) if exp_cnt is not None else 0,
            "exclusion_reason": "API response limit cap" if completeness == "SAMPLED_COVERAGE" else None,
            "coverage_completeness": completeness,
            "strategy_version": ver if ver else None,
            "strategy_version_status": ver if ver else STRATEGY_VERSION_UNAVAILABLE,
        }

    # 3. Gatekeeper VETO
    if scan_payload is None:
        categories["GATEKEEPER_VETO"] = {
            "expected_count": None,
            "expected_count_status": EXPECTED_COUNT_UNAVAILABLE,
            "eligible_count": 0,
            "not_emitted_count": 1,
            "unavailable_count": 0,
            "excluded_count": 0,
            "coverage_completeness": "NOT_EMITTED",
            "strategy_version": None,
            "strategy_version_status": STRATEGY_VERSION_UNAVAILABLE,
        }
    else:
        vetoed = scan_payload.get("avoid_or_vetoed") or []
        v_cnt = len(vetoed) if isinstance(vetoed, Sequence) else 0
        live_empty = str(scan_payload.get("market_sentiment") or "").upper() == "UNAVAILABLE"
        categories["GATEKEEPER_VETO"] = {
            "expected_count": None,
            "expected_count_status": EXPECTED_COUNT_UNAVAILABLE,
            "eligible_count": v_cnt,
            "not_emitted_count": 1 if (v_cnt == 0 and live_empty) else 0,
            "unavailable_count": 0,
            "excluded_count": 0,
            "coverage_completeness": "NOT_EMITTED" if (v_cnt == 0 and live_empty) else "SAMPLED_COVERAGE",
            "strategy_version": None,
            "strategy_version_status": STRATEGY_VERSION_UNAVAILABLE,
        }

    return categories


def assess_intraday_data_availability(state_dir: Path) -> Dict[str, Any]:
    """Inspect persisted intraday candle files read-only without fetching new market data."""
    chart_dir = Path(state_dir) / "chart_candles"
    if not chart_dir.exists() or not chart_dir.is_dir():
        return {
            "status": "UNAVAILABLE",
            "instruments_count": 0,
            "intervals": [],
            "completed_bars_total": 0,
            "developing_bars_total": 0,
            "session_dates": [],
            "data_sources": [],
            "continuity_gaps_detected": 0,
            "warnings": ["No persisted intraday chart_candles directory found."],
        }

    files = sorted(chart_dir.glob("ws_intraday_1m_*.json"))
    if not files:
        return {
            "status": "UNAVAILABLE",
            "instruments_count": 0,
            "intervals": [],
            "completed_bars_total": 0,
            "developing_bars_total": 0,
            "session_dates": [],
            "data_sources": [],
            "continuity_gaps_detected": 0,
            "warnings": ["No persisted intraday 1m files found."],
        }

    completed_total = 0
    developing_total = 0
    session_dates: set[str] = set()
    data_sources: set[str] = set()
    gaps_detected = 0

    for fp in files:
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
        except Exception:
            continue
        candles = raw if isinstance(raw, list) else (raw.get("candles") if isinstance(raw, dict) else [])
        if not isinstance(candles, list):
            continue
        prev_dt_by_session: Dict[str, datetime] = {}
        for c in candles:
            if not isinstance(c, Mapping):
                continue
            src = str(c.get("data_source") or "").strip()
            if src:
                data_sources.add(src)
            sdate = str(c.get("session_date") or "").strip()
            if sdate:
                session_dates.add(sdate)
            is_closed = c.get("is_closed")
            comp_status = str(c.get("data_completeness_status") or "").upper()
            if is_closed is True and comp_status != "DEVELOPING":
                completed_total += 1
                ts_raw = str(c.get("timestamp") or "").strip()
                if ts_raw and sdate:
                    try:
                        cur_dt = datetime.fromisoformat(ts_raw)
                        prev_dt = prev_dt_by_session.get(sdate)
                        if prev_dt is not None and (cur_dt - prev_dt).total_seconds() > 90:
                            gaps_detected += 1
                        prev_dt_by_session[sdate] = cur_dt
                    except ValueError:
                        pass
            else:
                developing_total += 1

    sorted_dates = sorted(session_dates)
    if completed_total == 0:
        status = "UNAVAILABLE"
    elif len(sorted_dates) < 3 or completed_total < 30:
        status = "INSUFFICIENT_HISTORY"
    elif gaps_detected > 0 or developing_total > 0:
        status = "PARTIALLY_AVAILABLE"
    else:
        status = "DATA_CONTINUITY_UNVERIFIED"

    warnings: List[str] = []
    if gaps_detected > 0:
        warnings.append(f"Detected {gaps_detected} intraday bar gaps (>90s) across persisted sessions.")
    if developing_total > 0:
        warnings.append(f"Excluded {developing_total} developing/unclosed intraday bars from completed count.")

    return {
        "status": status,
        "instruments_count": len(files),
        "intervals": ["1m"],
        "completed_bars_total": completed_total,
        "developing_bars_total": developing_total,
        "session_dates": sorted_dates,
        "data_sources": sorted(data_sources),
        "continuity_gaps_detected": gaps_detected,
        "warnings": warnings,
    }
