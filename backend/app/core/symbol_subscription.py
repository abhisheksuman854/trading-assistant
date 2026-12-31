"""Broker-agnostic NSE symbol token resolution and dynamic live-quote subscription manager."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import math
import re
import threading
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.app.data.fno_tokens import FNO_TOKEN_MAP

_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9 _.-]{0,23}$")
_SUPPORTED_EXCHANGES = {"NSE"}
_ANGEL_MAX_SUBSCRIPTIONS = 1000


class SubscriptionLifecycleState(str, Enum):
    """Explicit lifecycle states for dynamic symbol-level live-quote subscriptions."""

    NOT_REQUESTED = "NOT_REQUESTED"
    QUEUED = "QUEUED"
    TOKEN_UNAVAILABLE = "TOKEN_UNAVAILABLE"
    SUBSCRIPTION_PENDING = "SUBSCRIPTION_PENDING"
    SUBSCRIPTION_ACKNOWLEDGED = "SUBSCRIPTION_ACKNOWLEDGED"
    WAITING_FOR_FIRST_TICK = "WAITING_FOR_FIRST_TICK"
    LIVE_DATA_READY = "LIVE_DATA_READY"
    LIVE_DATA_STALE = "LIVE_DATA_STALE"
    SUBSCRIPTION_REJECTED = "SUBSCRIPTION_REJECTED"
    RATE_LIMITED = "RATE_LIMITED"
    CAPABILITY_UNAVAILABLE = "CAPABILITY_UNAVAILABLE"
    AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
    CONNECTION_LOST = "CONNECTION_LOST"


@dataclass(frozen=True)
class TokenResolutionResult:
    """Result of resolving a broker-specific instrument token from local metadata."""

    ok: bool
    broker_id: str
    exchange: str
    symbol: str
    token: Optional[str] = None
    is_index: bool = False
    reason: Optional[str] = None


def _parse_iso_utc(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        dt = value
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except ValueError:
        return None


def validate_symbol_input(raw_symbol: Any) -> Tuple[Optional[str], Optional[str]]:
    """Normalize and validate an NSE symbol string."""
    sym = str(raw_symbol or "").strip().upper()
    if not sym:
        return None, "EMPTY_SYMBOL"
    if not _SYMBOL_RE.match(sym):
        return None, "INVALID_SYMBOL_FORMAT"
    return sym, None


class BrokerTokenResolver:
    """
    Local-only broker-specific token resolver.
    Never assumes NSE trading symbols share tokens across brokers and never performs network calls.
    """

    def __init__(
        self,
        *,
        broker_token_masters: Optional[Mapping[str, Mapping[str, Mapping[str, Any]]]] = None,
    ) -> None:
        # Default only attaches verified local Angel One master; Groww & Zerodha have no local master.
        self._masters: Dict[str, Mapping[str, Mapping[str, Any]]] = {
            "angel_one": FNO_TOKEN_MAP,
        }
        if broker_token_masters:
            for bid, master in broker_token_masters.items():
                self._masters[str(bid).strip().lower()] = master

    def resolve(
        self,
        *,
        broker_id: Optional[str],
        symbol: str,
        exchange: str = "NSE",
    ) -> TokenResolutionResult:
        """Resolve (broker_id, exchange, symbol) to a validated broker-specific token."""
        bid = str(broker_id or "").strip().lower()
        exch = str(exchange or "NSE").strip().upper()
        norm_sym, sym_err = validate_symbol_input(symbol)
        if sym_err or not norm_sym:
            return TokenResolutionResult(
                ok=False,
                broker_id=bid,
                exchange=exch,
                symbol=str(symbol or "").strip().upper(),
                reason=sym_err or "INVALID_SYMBOL",
            )
        if exch not in _SUPPORTED_EXCHANGES:
            return TokenResolutionResult(
                ok=False,
                broker_id=bid,
                exchange=exch,
                symbol=norm_sym,
                reason=f"UNSUPPORTED_EXCHANGE ({exch})",
            )
        if not bid:
            return TokenResolutionResult(
                ok=False,
                broker_id="",
                exchange=exch,
                symbol=norm_sym,
                reason="NO_BROKER_SELECTED",
            )

        master = self._masters.get(bid)
        if master is None:
            return TokenResolutionResult(
                ok=False,
                broker_id=bid,
                exchange=exch,
                symbol=norm_sym,
                reason=f"NO_LOCAL_TOKEN_MASTER ({bid})",
            )

        matches: List[Tuple[str, Mapping[str, Any]]] = []
        for key, meta in master.items():
            if not isinstance(meta, Mapping):
                continue
            meta_sym = str(meta.get("symbol") or key).strip().upper()
            meta_exch = str(meta.get("exchange") or "NSE").strip().upper()
            if meta_sym == norm_sym and meta_exch == exch:
                matches.append((str(key), meta))

        if not matches:
            return TokenResolutionResult(
                ok=False,
                broker_id=bid,
                exchange=exch,
                symbol=norm_sym,
                reason=f"TOKEN_NOT_FOUND_IN_LOCAL_MASTER ({bid}:{exch}:{norm_sym})",
            )
        if len(matches) > 1:
            return TokenResolutionResult(
                ok=False,
                broker_id=bid,
                exchange=exch,
                symbol=norm_sym,
                reason=f"AMBIGUOUS_TOKEN_MAPPING ({bid}:{exch}:{norm_sym})",
            )

        _, meta = matches[0]
        if bool(meta.get("expired")) or bool(meta.get("is_expired")):
            return TokenResolutionResult(
                ok=False,
                broker_id=bid,
                exchange=exch,
                symbol=norm_sym,
                reason=f"EXPIRED_TOKEN_MAPPING ({bid}:{exch}:{norm_sym})",
            )

        token = str(meta.get("token") or "").strip()
        if not token:
            return TokenResolutionResult(
                ok=False,
                broker_id=bid,
                exchange=exch,
                symbol=norm_sym,
                reason=f"INVALID_EMPTY_TOKEN ({bid}:{exch}:{norm_sym})",
            )

        # Reject ambiguous duplicate token across distinct symbols in the same exchange/broker.
        token_owners = [
            str(m.get("symbol") or k).strip().upper()
            for k, m in master.items()
            if isinstance(m, Mapping)
            and str(m.get("token") or "").strip() == token
            and str(m.get("exchange") or "NSE").strip().upper() == exch
            and not bool(m.get("expired") or m.get("is_expired"))
        ]
        if len(set(token_owners)) > 1:
            return TokenResolutionResult(
                ok=False,
                broker_id=bid,
                exchange=exch,
                symbol=norm_sym,
                reason=f"AMBIGUOUS_SHARED_TOKEN ({token})",
            )

        return TokenResolutionResult(
            ok=True,
            broker_id=bid,
            exchange=exch,
            symbol=norm_sym,
            token=token,
            is_index=bool(meta.get("is_index", False)),
            reason=None,
        )


@dataclass
class SubscriptionRecord:
    """Mutable per-(broker, exchange, symbol) subscription state."""

    broker_id: str
    exchange: str
    symbol: str
    token: Optional[str] = None
    is_index: bool = False
    correlation_id: Optional[str] = None
    state: SubscriptionLifecycleState = SubscriptionLifecycleState.NOT_REQUESTED
    reason: Optional[str] = None
    requested_at_utc: Optional[str] = None
    acknowledged_at_utc: Optional[str] = None
    last_observation_timestamp: Optional[str] = None
    exchange_timestamp: Optional[str] = None
    last_sequence_number: Optional[int] = None
    last_price: Optional[float] = None
    freshness_state: str = "UNAVAILABLE"
    tick_count: int = 0
    dedup_hits: int = 0

    def to_dict(self, *, now_utc: Optional[datetime] = None, freshness_ttl_seconds: float = 15.0, market_session: str = "MARKET_CLOSED") -> Dict[str, Any]:
        ref_now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        eff_dt = _parse_iso_utc(self.exchange_timestamp) or _parse_iso_utc(self.last_observation_timestamp)
        age_sec: Optional[float] = None
        if eff_dt is not None:
            age_sec = round(max(0.0, (ref_now - eff_dt).total_seconds()), 2)

        effective_state = self.state
        effective_freshness = self.freshness_state
        effective_reason = self.reason

        if self.state in (SubscriptionLifecycleState.LIVE_DATA_READY, SubscriptionLifecycleState.LIVE_DATA_STALE):
            sticky_rejection = self.reason in {
                "DUPLICATE_TICK_IGNORED",
                "OUT_OF_ORDER_TICK_REJECTED",
                "INVALID_OR_MISSING_PRICE",
                "INVALID_OR_MISSING_EXCHANGE_TIMESTAMP",
            }
            if sticky_rejection:
                effective_state = self.state
                effective_freshness = self.freshness_state
                effective_reason = self.reason
            elif market_session != "REGULAR_MARKET_HOURS":
                effective_state = SubscriptionLifecycleState.LIVE_DATA_STALE
                effective_freshness = "STALE"
                effective_reason = f"OUTSIDE_TRADING_HOURS ({market_session})"
            elif age_sec is not None and age_sec > freshness_ttl_seconds:
                effective_state = SubscriptionLifecycleState.LIVE_DATA_STALE
                effective_freshness = "STALE"
                effective_reason = f"TICK_STALE ({age_sec}s > {freshness_ttl_seconds}s TTL)"
            elif eff_dt is not None and self.last_price is not None:
                effective_state = SubscriptionLifecycleState.LIVE_DATA_READY
                effective_freshness = "LIVE"
                effective_reason = None

        return {
            "broker_id": self.broker_id,
            "exchange": self.exchange,
            "symbol": self.symbol,
            "token": self.token,
            "is_index": self.is_index,
            "state": effective_state.value,
            "freshness_state": effective_freshness,
            "reason": effective_reason,
            "requested_at_utc": self.requested_at_utc,
            "acknowledged_at_utc": self.acknowledged_at_utc,
            "last_observation_timestamp": self.last_observation_timestamp,
            "exchange_timestamp": self.exchange_timestamp,
            "last_price": self.last_price,
            "age_seconds": age_sec,
            "tick_count": self.tick_count,
            "dedup_hits": self.dedup_hits,
            "live_ready": effective_state is SubscriptionLifecycleState.LIVE_DATA_READY,
        }


class SymbolSubscriptionManager:
    """
    Broker-agnostic, user-controlled dynamic symbol subscription manager.
    Enforces explicit broker selection, deduplication, queue capacity, rate limits,
    token validation, ack/first-tick separation, and zero cross-broker fallback.
    """

    def __init__(
        self,
        *,
        token_resolver: Optional[BrokerTokenResolver] = None,
        max_queue_size: int = 50,
        broker_limits: Optional[Mapping[str, int]] = None,
        rate_limit_max_requests: int = 10,
        rate_limit_window_seconds: float = 10.0,
        freshness_ttl_seconds: float = 15.0,
        clock: Optional[Callable[[], datetime]] = None,
        mono_clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._resolver = token_resolver or BrokerTokenResolver()
        self._max_queue_size = max(1, int(max_queue_size))
        self._broker_limits: Dict[str, int] = {
            "angel_one": _ANGEL_MAX_SUBSCRIPTIONS,
            "groww": 0,
            "zerodha": 0,
        }
        if broker_limits:
            for bid, lim in broker_limits.items():
                self._broker_limits[str(bid).strip().lower()] = max(0, int(lim))
        self._rate_limit_max = max(1, int(rate_limit_max_requests))
        self._rate_limit_window = max(0.1, float(rate_limit_window_seconds))
        self._freshness_ttl_seconds = float(freshness_ttl_seconds)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._mono_clock = mono_clock or time.monotonic
        self._lock = threading.RLock()
        self._records: Dict[Tuple[str, str, str], SubscriptionRecord] = {}
        self._pending_batches: Dict[str, Tuple[str, str, Tuple[str, ...], float]] = {}
        self._request_timestamps: Dict[str, List[float]] = {}

    def _is_rate_limited_locked(self, broker_id: str) -> bool:
        now_m = self._mono_clock()
        cutoff = now_m - self._rate_limit_window
        hist = [ts for ts in self._request_timestamps.get(broker_id, []) if ts > cutoff]
        self._request_timestamps[broker_id] = hist
        if len(hist) >= self._rate_limit_max:
            return True
        hist.append(now_m)
        return False

    def _active_tokens_for_broker_locked(
        self,
        broker_id: str,
        *,
        baseline_tokens: Optional[Sequence[str]] = None,
    ) -> set[str]:
        active_states = {
            SubscriptionLifecycleState.QUEUED,
            SubscriptionLifecycleState.SUBSCRIPTION_PENDING,
            SubscriptionLifecycleState.SUBSCRIPTION_ACKNOWLEDGED,
            SubscriptionLifecycleState.WAITING_FOR_FIRST_TICK,
            SubscriptionLifecycleState.LIVE_DATA_READY,
            SubscriptionLifecycleState.LIVE_DATA_STALE,
            SubscriptionLifecycleState.CONNECTION_LOST,
        }
        tokens = {str(t).strip() for t in (baseline_tokens or []) if str(t).strip()}
        for (bid, _, _), rec in self._records.items():
            if bid == broker_id and rec.token and rec.state in active_states:
                tokens.add(rec.token)
        return tokens

    def _active_count_for_broker_locked(
        self,
        broker_id: str,
        *,
        baseline_tokens: Optional[Sequence[str]] = None,
    ) -> int:
        return len(self._active_tokens_for_broker_locked(broker_id, baseline_tokens=baseline_tokens))

    def _prune_pending_batches_locked(self, now_mono: float, ttl_seconds: float = 30.0) -> None:
        expired = [
            cid
            for cid, (_, _, _, ts) in self._pending_batches.items()
            if (now_mono - ts) > ttl_seconds
        ]
        for cid in expired:
            self._pending_batches.pop(cid, None)

    def request_subscriptions(
        self,
        *,
        selected_broker: Optional[str],
        authenticated: bool,
        capability_supported: bool,
        ws_connected: bool,
        symbols: Sequence[str],
        exchange: str = "NSE",
        adapter: Any = None,
        baseline_tokens: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Explicitly queue and submit subscription requests for user-selected symbols."""
        bid = str(selected_broker or "").strip().lower() or None
        exch = str(exchange or "NSE").strip().upper() or "NSE"
        now_iso = self._clock().astimezone(timezone.utc).isoformat()
        results: List[Dict[str, Any]] = []

        if not bid:
            return {
                "ok": False,
                "selected_broker": None,
                "state": SubscriptionLifecycleState.AUTHENTICATION_REQUIRED.value,
                "reason": "NO_BROKER_SELECTED",
                "results": [],
                "cross_broker_fallback_used": False,
                "order_execution_enabled": False,
            }

        with self._lock:
            if not authenticated:
                for raw in symbols:
                    sym, _ = validate_symbol_input(raw)
                    results.append({
                        "symbol": sym or str(raw or "").strip().upper(),
                        "exchange": exch,
                        "state": SubscriptionLifecycleState.AUTHENTICATION_REQUIRED.value,
                        "reason": "SELECTED_BROKER_UNAUTHENTICATED",
                    })
                return {
                    "ok": False,
                    "selected_broker": bid,
                    "state": SubscriptionLifecycleState.AUTHENTICATION_REQUIRED.value,
                    "reason": "SELECTED_BROKER_UNAUTHENTICATED",
                    "results": results,
                    "cross_broker_fallback_used": False,
                    "order_execution_enabled": False,
                }

            if not capability_supported:
                for raw in symbols:
                    sym, _ = validate_symbol_input(raw)
                    results.append({
                        "symbol": sym or str(raw or "").strip().upper(),
                        "exchange": exch,
                        "state": SubscriptionLifecycleState.CAPABILITY_UNAVAILABLE.value,
                        "reason": f"DYNAMIC_SUBSCRIPTION_UNSUPPORTED ({bid})",
                    })
                return {
                    "ok": False,
                    "selected_broker": bid,
                    "state": SubscriptionLifecycleState.CAPABILITY_UNAVAILABLE.value,
                    "reason": f"DYNAMIC_SUBSCRIPTION_UNSUPPORTED ({bid})",
                    "results": results,
                    "cross_broker_fallback_used": False,
                    "order_execution_enabled": False,
                }

            if self._is_rate_limited_locked(bid):
                for raw in symbols:
                    sym, _ = validate_symbol_input(raw)
                    results.append({
                        "symbol": sym or str(raw or "").strip().upper(),
                        "exchange": exch,
                        "state": SubscriptionLifecycleState.RATE_LIMITED.value,
                        "reason": "SUBSCRIPTION_RATE_LIMIT_EXCEEDED",
                    })
                return {
                    "ok": False,
                    "selected_broker": bid,
                    "state": SubscriptionLifecycleState.RATE_LIMITED.value,
                    "reason": "SUBSCRIPTION_RATE_LIMIT_EXCEEDED",
                    "results": results,
                    "cross_broker_fallback_used": False,
                    "order_execution_enabled": False,
                }

            broker_limit = self._broker_limits.get(bid, 0)
            occupied_tokens = self._active_tokens_for_broker_locked(bid, baseline_tokens=baseline_tokens)
            to_subscribe: List[SubscriptionRecord] = []
            resolved_tokens: Dict[str, str] = {}
            pending_result_idx: Dict[str, int] = {}

            for raw in symbols:
                norm_sym, sym_err = validate_symbol_input(raw)
                if sym_err or not norm_sym:
                    results.append({
                        "symbol": str(raw or "").strip().upper(),
                        "exchange": exch,
                        "state": SubscriptionLifecycleState.SUBSCRIPTION_REJECTED.value,
                        "reason": sym_err or "INVALID_SYMBOL",
                    })
                    continue

                key = (bid, exch, norm_sym)
                existing = self._records.get(key)
                if existing and existing.state in {
                    SubscriptionLifecycleState.QUEUED,
                    SubscriptionLifecycleState.SUBSCRIPTION_PENDING,
                    SubscriptionLifecycleState.SUBSCRIPTION_ACKNOWLEDGED,
                    SubscriptionLifecycleState.WAITING_FOR_FIRST_TICK,
                    SubscriptionLifecycleState.LIVE_DATA_READY,
                    SubscriptionLifecycleState.LIVE_DATA_STALE,
                }:
                    existing.dedup_hits += 1
                    results.append({
                        "symbol": norm_sym,
                        "exchange": exch,
                        "token": existing.token,
                        "state": existing.state.value,
                        "reason": "ALREADY_SUBSCRIBED_OR_QUEUED",
                        "deduplicated": True,
                    })
                    continue

                tok_res = self._resolver.resolve(broker_id=bid, symbol=norm_sym, exchange=exch)
                if not tok_res.ok or not tok_res.token:
                    rec = SubscriptionRecord(
                        broker_id=bid,
                        exchange=exch,
                        symbol=norm_sym,
                        token=None,
                        state=SubscriptionLifecycleState.TOKEN_UNAVAILABLE,
                        reason=tok_res.reason or "TOKEN_UNAVAILABLE",
                        requested_at_utc=now_iso,
                    )
                    self._records[key] = rec
                    results.append({
                        "symbol": norm_sym,
                        "exchange": exch,
                        "state": rec.state.value,
                        "reason": rec.reason,
                    })
                    continue

                if len(self._records) >= self._max_queue_size and key not in self._records:
                    results.append({
                        "symbol": norm_sym,
                        "exchange": exch,
                        "state": SubscriptionLifecycleState.SUBSCRIPTION_REJECTED.value,
                        "reason": f"QUEUE_CAPACITY_EXCEEDED (max={self._max_queue_size})",
                    })
                    continue

                token_already_counted = tok_res.token in occupied_tokens
                projected_count = len(occupied_tokens) + (0 if token_already_counted else 1)
                if projected_count > broker_limit:
                    results.append({
                        "symbol": norm_sym,
                        "exchange": exch,
                        "state": SubscriptionLifecycleState.SUBSCRIPTION_REJECTED.value,
                        "reason": "SUBSCRIPTION_LIMIT_REACHED",
                    })
                    continue

                occupied_tokens.add(tok_res.token)

                rec = SubscriptionRecord(
                    broker_id=bid,
                    exchange=exch,
                    symbol=norm_sym,
                    token=tok_res.token,
                    is_index=tok_res.is_index,
                    state=SubscriptionLifecycleState.QUEUED,
                    reason=None,
                    requested_at_utc=now_iso,
                )
                self._records[key] = rec
                to_subscribe.append(rec)
                resolved_tokens[norm_sym] = tok_res.token
                pending_result_idx[norm_sym] = len(results)
                results.append({
                    "symbol": norm_sym,
                    "exchange": exch,
                    "token": tok_res.token,
                    "state": rec.state.value,
                    "reason": None,
                })

            if to_subscribe:
                if not ws_connected:
                    for rec in to_subscribe:
                        rec.state = SubscriptionLifecycleState.CONNECTION_LOST
                        rec.reason = "WEBSOCKET_DISCONNECTED"
                        results[pending_result_idx[rec.symbol]] = {
                            "symbol": rec.symbol,
                            "exchange": rec.exchange,
                            "token": rec.token,
                            "state": rec.state.value,
                            "reason": rec.reason,
                        }
                elif adapter is not None and hasattr(adapter, "subscribe_quotes"):
                    try:
                        resp = adapter.subscribe_quotes(
                            [r.symbol for r in to_subscribe],
                            exchange=exch,
                            resolved_tokens=resolved_tokens,
                        )
                    except Exception:
                        resp = {"ok": False, "rejected": True, "reason": "ADAPTER_SUBSCRIBE_FAILED"}

                    acked = bool(isinstance(resp, Mapping) and resp.get("acknowledged", False))
                    rejected = bool(isinstance(resp, Mapping) and resp.get("rejected", False))
                    rate_limited = bool(isinstance(resp, Mapping) and resp.get("rate_limited", False))
                    corr_id = str(resp.get("correlation_id") or "").strip() if isinstance(resp, Mapping) else ""
                    resp_reason = str(resp.get("reason") or "") if isinstance(resp, Mapping) else ""
                    if corr_id and not rejected and not rate_limited and not acked:
                        self._prune_pending_batches_locked(self._mono_clock())
                        self._pending_batches[corr_id] = (
                            bid,
                            exch,
                            tuple(r.symbol for r in to_subscribe),
                            self._mono_clock(),
                        )
                    for rec in to_subscribe:
                        rec.correlation_id = corr_id or None
                        if rate_limited:
                            rec.state = SubscriptionLifecycleState.RATE_LIMITED
                            rec.reason = resp_reason or "BROKER_RATE_LIMITED"
                        elif rejected:
                            rec.state = SubscriptionLifecycleState.SUBSCRIPTION_REJECTED
                            rec.reason = resp_reason or "SUBSCRIPTION_REJECTED"
                        elif acked:
                            rec.state = SubscriptionLifecycleState.WAITING_FOR_FIRST_TICK
                            rec.acknowledged_at_utc = now_iso
                            rec.reason = "NO_FIRST_TICK_RECEIVED"
                        else:
                            rec.state = SubscriptionLifecycleState.SUBSCRIPTION_PENDING
                            rec.reason = resp_reason or "AWAITING_BROKER_ACK"
                        results[pending_result_idx[rec.symbol]] = {
                            "symbol": rec.symbol,
                            "exchange": rec.exchange,
                            "token": rec.token,
                            "correlation_id": rec.correlation_id,
                            "state": rec.state.value,
                            "reason": rec.reason,
                        }
                else:
                    for rec in to_subscribe:
                        rec.state = SubscriptionLifecycleState.CAPABILITY_UNAVAILABLE
                        rec.reason = f"ADAPTER_SUBSCRIBE_NOT_IMPLEMENTED ({bid})"
                        results[pending_result_idx[rec.symbol]] = {
                            "symbol": rec.symbol,
                            "exchange": rec.exchange,
                            "token": rec.token,
                            "state": rec.state.value,
                            "reason": rec.reason,
                        }

        return {
            "ok": any(
                r.get("state")
                in {
                    SubscriptionLifecycleState.SUBSCRIPTION_PENDING.value,
                    SubscriptionLifecycleState.SUBSCRIPTION_ACKNOWLEDGED.value,
                    SubscriptionLifecycleState.WAITING_FOR_FIRST_TICK.value,
                    SubscriptionLifecycleState.LIVE_DATA_READY.value,
                }
                for r in results
            ),
            "selected_broker": bid,
            "exchange": exch,
            "results": results,
            "cross_broker_fallback_used": False,
            "order_execution_enabled": False,
        }

    def handle_correlation_ack(
        self,
        *,
        broker_id: str,
        correlation_id: str,
        ok: bool = True,
        tokens: Optional[Sequence[str]] = None,
        reason: Optional[str] = None,
    ) -> List[str]:
        """Apply an acknowledgement or rejection ONLY to the symbols matching correlation_id."""
        bid = str(broker_id or "").strip().lower()
        cid = str(correlation_id or "").strip()
        if not bid or not cid:
            return []
        now_iso = self._clock().astimezone(timezone.utc).isoformat()
        tok_filter = {str(t).strip() for t in (tokens or []) if str(t).strip()}
        updated_syms: List[str] = []
        with self._lock:
            self._prune_pending_batches_locked(self._mono_clock())
            batch = self._pending_batches.pop(cid, None)
            if batch is None or batch[0] != bid:
                return []
            _, exch, batch_syms, _ = batch
            for sym in batch_syms:
                rec = self._records.get((bid, exch, sym))
                if rec is None or rec.correlation_id != cid:
                    continue
                if tok_filter and rec.token and rec.token not in tok_filter:
                    continue
                if rec.state not in {
                    SubscriptionLifecycleState.QUEUED,
                    SubscriptionLifecycleState.SUBSCRIPTION_PENDING,
                    SubscriptionLifecycleState.CONNECTION_LOST,
                }:
                    continue
                if ok:
                    rec.state = SubscriptionLifecycleState.WAITING_FOR_FIRST_TICK
                    rec.acknowledged_at_utc = now_iso
                    rec.reason = "NO_FIRST_TICK_RECEIVED"
                else:
                    rec.state = SubscriptionLifecycleState.SUBSCRIPTION_REJECTED
                    rec.reason = reason or "SUBSCRIPTION_REJECTED"
                updated_syms.append(sym)
        return updated_syms

    def mark_acknowledged(self, *, broker_id: str, symbols: Sequence[str], exchange: str = "NSE") -> None:
        bid = str(broker_id or "").strip().lower()
        exch = str(exchange or "NSE").strip().upper()
        now_iso = self._clock().astimezone(timezone.utc).isoformat()
        with self._lock:
            for raw in symbols:
                sym, _ = validate_symbol_input(raw)
                if not sym:
                    continue
                rec = self._records.get((bid, exch, sym))
                if rec and rec.state in {
                    SubscriptionLifecycleState.QUEUED,
                    SubscriptionLifecycleState.SUBSCRIPTION_PENDING,
                    SubscriptionLifecycleState.CONNECTION_LOST,
                }:
                    rec.state = SubscriptionLifecycleState.WAITING_FOR_FIRST_TICK
                    rec.acknowledged_at_utc = now_iso
                    rec.reason = "NO_FIRST_TICK_RECEIVED"

    def record_observation(
        self,
        *,
        broker_id: str,
        symbol: str,
        exchange: str = "NSE",
        token: Optional[str] = None,
        price: Any = None,
        exchange_timestamp: Any = None,
        observation_timestamp: Any = None,
        sequence_number: Optional[int] = None,
        is_heartbeat: bool = False,
        is_index_tick: bool = False,
        market_session: str = "REGULAR_MARKET_HOURS",
    ) -> Optional[Dict[str, Any]]:
        """Update subscription readiness ONLY from a validated, non-heartbeat, in-order symbol tick."""
        bid = str(broker_id or "").strip().lower()
        exch = str(exchange or "NSE").strip().upper()
        norm_sym, _ = validate_symbol_input(symbol)
        if not bid or not norm_sym:
            return None

        with self._lock:
            rec = self._records.get((bid, exch, norm_sym))
            if rec is None:
                return None

            # Heartbeats never count as symbol price observations.
            if is_heartbeat:
                return rec.to_dict(
                    now_utc=self._clock(),
                    freshness_ttl_seconds=self._freshness_ttl_seconds,
                    market_session=market_session,
                )

            # Index ticks never establish equity coverage.
            if is_index_tick and not rec.is_index:
                return rec.to_dict(
                    now_utc=self._clock(),
                    freshness_ttl_seconds=self._freshness_ttl_seconds,
                    market_session=market_session,
                )

            # Token mismatch guard.
            if token is not None and rec.token and str(token).strip() != rec.token:
                return rec.to_dict(
                    now_utc=self._clock(),
                    freshness_ttl_seconds=self._freshness_ttl_seconds,
                    market_session=market_session,
                )

            # Price validation.
            try:
                if price is None or isinstance(price, bool):
                    raise ValueError("missing price")
                px = float(price)
                if not math.isfinite(px) or px <= 0:
                    raise ValueError("non-positive price")
            except (TypeError, ValueError):
                rec.state = SubscriptionLifecycleState.LIVE_DATA_STALE
                rec.freshness_state = "UNAVAILABLE"
                rec.reason = "INVALID_OR_MISSING_PRICE"
                return rec.to_dict(
                    now_utc=self._clock(),
                    freshness_ttl_seconds=self._freshness_ttl_seconds,
                    market_session=market_session,
                )

            exch_dt = _parse_iso_utc(exchange_timestamp)
            obs_dt = _parse_iso_utc(observation_timestamp) or self._clock().astimezone(timezone.utc)
            if exch_dt is None:
                rec.state = SubscriptionLifecycleState.LIVE_DATA_STALE
                rec.freshness_state = "STALE"
                rec.reason = "INVALID_OR_MISSING_EXCHANGE_TIMESTAMP"
                return rec.to_dict(
                    now_utc=self._clock(),
                    freshness_ttl_seconds=self._freshness_ttl_seconds,
                    market_session=market_session,
                )

            # Duplicate / out-of-order rejection.
            prev_exch_dt = _parse_iso_utc(rec.exchange_timestamp)
            if prev_exch_dt is not None:
                if exch_dt < prev_exch_dt:
                    rec.state = SubscriptionLifecycleState.LIVE_DATA_STALE
                    rec.freshness_state = "STALE"
                    rec.reason = "OUT_OF_ORDER_TICK_REJECTED"
                    return rec.to_dict(
                        now_utc=self._clock(),
                        freshness_ttl_seconds=self._freshness_ttl_seconds,
                        market_session=market_session,
                    )
                if exch_dt == prev_exch_dt and (
                    sequence_number is None
                    or rec.last_sequence_number is None
                    or sequence_number <= rec.last_sequence_number
                ):
                    rec.state = SubscriptionLifecycleState.LIVE_DATA_STALE
                    rec.freshness_state = "STALE"
                    rec.reason = "DUPLICATE_TICK_IGNORED"
                    return rec.to_dict(
                        now_utc=self._clock(),
                        freshness_ttl_seconds=self._freshness_ttl_seconds,
                        market_session=market_session,
                    )

            rec.last_price = px
            rec.exchange_timestamp = exch_dt.isoformat()
            rec.last_observation_timestamp = obs_dt.isoformat()
            if sequence_number is not None:
                rec.last_sequence_number = int(sequence_number)
            rec.tick_count += 1

            now_utc = self._clock().astimezone(timezone.utc)
            age_sec = max(0.0, (now_utc - exch_dt).total_seconds())
            if market_session != "REGULAR_MARKET_HOURS":
                rec.state = SubscriptionLifecycleState.LIVE_DATA_STALE
                rec.freshness_state = "STALE"
                rec.reason = f"OUTSIDE_TRADING_HOURS ({market_session})"
            elif age_sec > self._freshness_ttl_seconds:
                rec.state = SubscriptionLifecycleState.LIVE_DATA_STALE
                rec.freshness_state = "STALE"
                rec.reason = f"TICK_STALE ({round(age_sec, 2)}s > {self._freshness_ttl_seconds}s TTL)"
            else:
                rec.state = SubscriptionLifecycleState.LIVE_DATA_READY
                rec.freshness_state = "LIVE"
                rec.reason = None

            return rec.to_dict(
                now_utc=now_utc,
                freshness_ttl_seconds=self._freshness_ttl_seconds,
                market_session=market_session,
            )

    def unsubscribe_symbols(
        self,
        *,
        selected_broker: Optional[str],
        symbols: Sequence[str],
        exchange: str = "NSE",
        adapter: Any = None,
        baseline_tokens: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        """Explicitly unsubscribe user-requested symbols without removing baseline-required tokens."""
        bid = str(selected_broker or "").strip().lower() or None
        exch = str(exchange or "NSE").strip().upper() or "NSE"
        if not bid:
            return {
                "ok": False,
                "selected_broker": None,
                "reason": "NO_BROKER_SELECTED",
                "unsubscribed": [],
                "preserved_baseline": [],
                "cross_broker_fallback_used": False,
            }

        baseline_set = {str(t).strip() for t in (baseline_tokens or []) if str(t).strip()}
        removed: List[str] = []
        preserved_baseline: List[str] = []
        transport_remove_syms: List[str] = []
        tokens_to_remove: Dict[str, str] = {}
        with self._lock:
            for raw in symbols:
                sym, _ = validate_symbol_input(raw)
                if not sym:
                    continue
                rec = self._records.pop((bid, exch, sym), None)
                if rec is not None:
                    removed.append(sym)
                    if rec.correlation_id:
                        self._pending_batches.pop(rec.correlation_id, None)
                    if rec.token and rec.token in baseline_set:
                        preserved_baseline.append(sym)
                    else:
                        transport_remove_syms.append(sym)
                        if rec.token:
                            tokens_to_remove[sym] = rec.token

            if transport_remove_syms and adapter is not None and hasattr(adapter, "unsubscribe_quotes"):
                try:
                    adapter.unsubscribe_quotes(
                        transport_remove_syms,
                        exchange=exch,
                        resolved_tokens=tokens_to_remove,
                    )
                except Exception:
                    pass

        return {
            "ok": True,
            "selected_broker": bid,
            "exchange": exch,
            "unsubscribed": removed,
            "preserved_baseline": preserved_baseline,
            "cross_broker_fallback_used": False,
        }

    def on_connection_lost(self, *, broker_id: str) -> None:
        bid = str(broker_id or "").strip().lower()
        with self._lock:
            for (rec_bid, _, _), rec in self._records.items():
                if rec_bid == bid and rec.state in {
                    SubscriptionLifecycleState.SUBSCRIPTION_PENDING,
                    SubscriptionLifecycleState.SUBSCRIPTION_ACKNOWLEDGED,
                    SubscriptionLifecycleState.WAITING_FOR_FIRST_TICK,
                    SubscriptionLifecycleState.LIVE_DATA_READY,
                    SubscriptionLifecycleState.LIVE_DATA_STALE,
                }:
                    rec.state = SubscriptionLifecycleState.CONNECTION_LOST
                    rec.freshness_state = "UNAVAILABLE"
                    rec.reason = "WEBSOCKET_DISCONNECTED"

    def restore_on_reconnect(self, *, broker_id: str, adapter: Any) -> Dict[str, Any]:
        """Restore active subscriptions for the same broker after reconnection (no cross-broker switch)."""
        bid = str(broker_id or "").strip().lower()
        restored: List[str] = []
        with self._lock:
            by_exch: Dict[str, List[SubscriptionRecord]] = {}
            for (rec_bid, exch, _), rec in self._records.items():
                if rec_bid == bid and rec.token and rec.state in {
                    SubscriptionLifecycleState.CONNECTION_LOST,
                    SubscriptionLifecycleState.QUEUED,
                    SubscriptionLifecycleState.SUBSCRIPTION_PENDING,
                    SubscriptionLifecycleState.WAITING_FOR_FIRST_TICK,
                    SubscriptionLifecycleState.LIVE_DATA_READY,
                    SubscriptionLifecycleState.LIVE_DATA_STALE,
                }:
                    by_exch.setdefault(exch, []).append(rec)

            for exch, recs in by_exch.items():
                if adapter is not None and hasattr(adapter, "subscribe_quotes"):
                    tokens = {r.symbol: str(r.token) for r in recs if r.token}
                    resp = adapter.subscribe_quotes([r.symbol for r in recs], exchange=exch, resolved_tokens=tokens)
                    acked = bool(isinstance(resp, Mapping) and resp.get("acknowledged", False))
                    for r in recs:
                        r.state = (
                            SubscriptionLifecycleState.WAITING_FOR_FIRST_TICK
                            if acked
                            else SubscriptionLifecycleState.SUBSCRIPTION_PENDING
                        )
                        r.freshness_state = "UNAVAILABLE"
                        r.reason = "NO_FIRST_TICK_RECEIVED" if acked else "AWAITING_BROKER_ACK"
                        restored.append(r.symbol)

        return {"broker_id": bid, "restored": restored, "cross_broker_fallback_used": False}

    def get_record(self, *, broker_id: Optional[str], symbol: str, exchange: str = "NSE") -> Optional[SubscriptionRecord]:
        bid = str(broker_id or "").strip().lower()
        exch = str(exchange or "NSE").strip().upper()
        sym, _ = validate_symbol_input(symbol)
        if not bid or not sym:
            return None
        with self._lock:
            return self._records.get((bid, exch, sym))

    def snapshot(
        self,
        *,
        selected_broker: Optional[str],
        market_session: str = "MARKET_CLOSED",
    ) -> Dict[str, Any]:
        bid = str(selected_broker or "").strip().lower() or None
        now_utc = self._clock()
        with self._lock:
            items = [
                rec.to_dict(
                    now_utc=now_utc,
                    freshness_ttl_seconds=self._freshness_ttl_seconds,
                    market_session=market_session,
                )
                for (rec_bid, _, _), rec in sorted(self._records.items(), key=lambda kv: kv[0])
                if bid is None or rec_bid == bid
            ]
            limit = self._broker_limits.get(bid, 0) if bid else 0
            active_cnt = self._active_count_for_broker_locked(bid) if bid else 0
        return {
            "selected_broker": bid,
            "queue_capacity": self._max_queue_size,
            "total_tracked": len(items),
            "active_count": active_cnt,
            "broker_subscription_limit": limit,
            "subscriptions": items,
            "cross_broker_fallback_used": False,
            "auto_subscribe_enabled": False,
            "read_only": True,
            "order_execution_enabled": False,
        }
