"""Thin, read-only adapter wrapping AngelOneSmartAPIProvider and AngelOneSmartWebSocketFeed."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional

from backend.app.brokers.capabilities import ANGEL_ONE_DESCRIPTOR, CapabilityState
from backend.app.brokers.contracts import (
    ConnectionState,
    DataProvenance,
    InstrumentIdentity,
    MarketQuote,
    OpenPosition,
    ProviderId,
)
from backend.app.data.angel_one import TOKEN_MAP


def _parse_iso_datetime(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError:
        return None


def _opt_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return float(value)


def _opt_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return int(value)


class AngelOneBrokerAdapter:
    """
    Read-only adapter over existing AngelOneSmartAPIProvider and AngelOneSmartWebSocketFeed.
    Construction and status inspection perform zero network calls, auth attempts, or subscriptions.
    """

    provider_id: ProviderId = ProviderId.ANGEL_ONE

    def __init__(
        self,
        provider: Any = None,
        ws_feed: Any = None,
        health_snapshot: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self._provider = provider
        self._ws_feed = ws_feed
        self._health_snapshot = health_snapshot

    def inspect_status(self, health_snapshot: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """Return sanitized connection, freshness, and capability status without network I/O."""
        snap = health_snapshot if health_snapshot is not None else (self._health_snapshot or {})
        signals = snap.get("signals") if isinstance(snap.get("signals"), Mapping) else {}

        ws_diag: Dict[str, Any] = {}
        if self._ws_feed is not None and hasattr(self._ws_feed, "get_diagnostics"):
            raw_diag = self._ws_feed.get_diagnostics()
            if isinstance(raw_diag, Mapping):
                ws_diag = dict(raw_diag)

        is_auth = bool(getattr(self._provider, "is_authenticated", False)) if self._provider is not None else False
        has_jwt = bool(getattr(self._provider, "jwt_token", None)) if self._provider is not None else False
        authenticated = bool(is_auth and has_jwt)

        has_creds = bool(
            self._provider is not None
            and getattr(self._provider, "api_key", "")
            and getattr(self._provider, "client_code", "")
        )
        ws_running = bool(ws_diag.get("running", False))
        valid_ticks = int(ws_diag.get("valid_tick_count", 0) or 0)
        stale_ticks = int(signals.get("stale_exchange_tick_count", 0) or 0)
        auth_expired = bool(ws_diag.get("auth_expired", False))
        rest_auth_error = getattr(self._provider, "last_auth_error", None) if self._provider is not None else None
        rest_error = getattr(self._provider, "last_rest_error", None) if self._provider is not None else None
        rest_auth_expired = bool(
            isinstance(rest_auth_error, Mapping) and rest_auth_error.get("category") == "REST_AUTH_EXPIRED"
        ) or str(signals.get("broker_auth_status") or "").upper() == "EXPIRED"
        rest_forbidden = bool(
            isinstance(rest_error, Mapping) and rest_error.get("category") == "REST_FORBIDDEN"
        )
        snap_data_status = str(snap.get("data_status") or "").upper()
        snap_freshness = str(signals.get("market_data_freshness") or "").upper()

        if snap_freshness:
            freshness_status = snap_freshness if snap_freshness in {"LIVE", "FRESH", "STALE", "UNAVAILABLE"} else "UNKNOWN"
        elif snap_data_status == "LIVE" or (ws_running and valid_ticks > 0 and ws_diag.get("last_valid_tick_utc")):
            freshness_status = "FRESH"
        elif ws_running and stale_ticks > 0:
            freshness_status = "STALE"
        else:
            freshness_status = "UNAVAILABLE"

        has_fresh_evidence = freshness_status in {"LIVE", "FRESH"}

        if self._provider is None:
            conn_state = ConnectionState.NOT_CONFIGURED
            reason = "Angel One provider instance is not attached."
        elif auth_expired:
            conn_state = ConnectionState.AUTH_REQUIRED
            reason = "Broker WebSocket session expired; explicit re-authentication required."
        elif not authenticated:
            if not has_creds:
                conn_state = ConnectionState.NOT_CONFIGURED
                reason = "Angel One credentials missing or not configured."
            elif rest_auth_expired:
                conn_state = ConnectionState.AUTH_REQUIRED
                err_code = rest_auth_error.get("error_code") if isinstance(rest_auth_error, Mapping) else None
                err_op = rest_auth_error.get("operation") if isinstance(rest_auth_error, Mapping) else None
                reason = (
                    f"Angel One REST session expired ({err_code} on {err_op}); explicit re-authentication required."
                    if err_code
                    else "Angel One REST session expired; explicit re-authentication required."
                )
            else:
                conn_state = ConnectionState.AUTH_REQUIRED
                reason = "Explicit Angel One login required to start a broker session (no auto-login on startup)."
        elif has_fresh_evidence and (snap_data_status == "LIVE" or (ws_running and valid_ticks > 0)):
            conn_state = ConnectionState.CONNECTED
            reason = "Authenticated broker session with verified fresh live market feed."
        elif ws_running:
            conn_state = ConnectionState.AUTHENTICATED
            reason = f"Authenticated, but feed freshness is {freshness_status} (not verified fresh)."
        else:
            conn_state = ConnectionState.AUTHENTICATED
            reason = "Authenticated REST session; WebSocket data stream is not running."

        last_ts = (
            ws_diag.get("last_valid_tick_utc")
            or signals.get("last_market_data_timestamp")
            or signals.get("last_rest_snapshot_timestamp")
        )

        sanitized_diag = {
            "ws_running": ws_running,
            "connection_gen": int(ws_diag.get("connection_gen", 0) or 0),
            "subscribed_instrument_count": int(ws_diag.get("subscribed_instrument_count", 0) or 0),
            "valid_tick_count": valid_ticks,
            "decode_error_count": int(ws_diag.get("decode_error_count", 0) or 0),
            "reconnect_attempts": int(ws_diag.get("reconnect_attempts", 0) or 0),
            "auth_expired": auth_expired,
            "last_disconnect_reason": ws_diag.get("last_disconnect_reason"),
            "freshness_status": freshness_status,
            "last_rest_error": dict(rest_error) if isinstance(rest_error, Mapping) else None,
        }
        caps = {cap.value: state.value for cap, state in ANGEL_ONE_DESCRIPTOR.capabilities.items()}
        if rest_forbidden and isinstance(rest_error, Mapping) and rest_error.get("operation") == "fetch_historical_candles":
            caps["historical_candles"] = "UNAVAILABLE"

        return {
            "provider_id": self.provider_id.value,
            "display_name": ANGEL_ONE_DESCRIPTOR.display_name,
            "connection_state": conn_state.value,
            "authenticated": authenticated,
            "data_connected": conn_state.is_data_connected,
            "read_only": True,
            "capabilities": caps,
            "last_authenticated_at": signals.get("last_broker_auth_timestamp"),
            "last_known_data_timestamp": last_ts,
            "diagnostics": sanitized_diag,
            "reason": reason,
        }

    def normalize_quote(
        self,
        raw_quote: Mapping[str, Any],
        *,
        exchange: str = "NSE",
        segment: str = "CM",
        token: Optional[str] = None,
    ) -> MarketQuote:
        """Normalize an AngelOneSmartAPIProvider.get_quote() or cached_quotes dict into MarketQuote."""
        symbol = str(raw_quote.get("symbol") or "").strip().upper()
        meta = TOKEN_MAP.get(symbol, {})
        resolved_token = str(token or raw_quote.get("token") or meta.get("token") or "UNSPECIFIED")
        resolved_exchange = str(raw_quote.get("exchange") or meta.get("exch_seg") or exchange).upper()
        avail = str(raw_quote.get("data_status") or "UNAVAILABLE").upper()
        freshness = "LIVE" if avail == "LIVE" else "UNAVAILABLE"

        instrument = InstrumentIdentity(
            provider_id=self.provider_id,
            exchange=resolved_exchange,
            trading_symbol=symbol or "UNKNOWN",
            segment=segment.upper(),
            provider_instrument_token=resolved_token,
        )
        provenance = DataProvenance(
            provider_id=self.provider_id,
            source="ANGEL_ONE_REST" if avail == "LIVE" else "ANGEL_ONE_UNAVAILABLE",
            availability_status=avail,
            freshness_status=freshness,
            received_timestamp=_parse_iso_datetime(raw_quote.get("last_updated_at")),
        )
        return MarketQuote(
            instrument=instrument,
            provenance=provenance,
            last_price=_opt_float(raw_quote.get("ltp")),
            open_price=_opt_float(raw_quote.get("open")),
            high_price=_opt_float(raw_quote.get("high")),
            low_price=_opt_float(raw_quote.get("low")),
            prev_close=_opt_float(raw_quote.get("close")),
            volume=_opt_int(raw_quote.get("volume") if "volume" in raw_quote else raw_quote.get("tradeVolume")),
        )

    def normalize_position(self, raw_pos: Mapping[str, Any]) -> OpenPosition:
        """Normalize a parsed position item from AngelOneSmartAPIProvider.get_live_positions()."""
        trading_symbol = str(raw_pos.get("tradingsymbol") or raw_pos.get("symbol") or "UNKNOWN").strip().upper()
        instr_type = str(raw_pos.get("instrument") or "EQ").strip().upper()
        opt_type = raw_pos.get("option_type")
        strike = _opt_float(raw_pos.get("strike"))
        is_fo = bool(opt_type or strike is not None or instr_type in {"OPTIDX", "OPTSTK", "FUTIDX", "FUTSTK"})
        segment = "FO" if is_fo else "CM"
        exchange = str(raw_pos.get("exchange") or ("NFO" if is_fo else "NSE")).upper()

        instrument = InstrumentIdentity(
            provider_id=self.provider_id,
            exchange=exchange,
            trading_symbol=trading_symbol,
            segment=segment,
            provider_instrument_token=str(raw_pos.get("symboltoken") or trading_symbol),
            strike=strike,
            derivative_type=str(opt_type).upper() if opt_type else None,
            quantity_unit="CONTRACTS" if is_fo else "SHARES",
        )
        provenance = DataProvenance(
            provider_id=self.provider_id,
            source="ANGEL_ONE_POSITION",
            availability_status="AVAILABLE",
            freshness_status="FRESH",
        )
        return OpenPosition(
            instrument=instrument,
            provenance=provenance,
            net_quantity=_opt_int(raw_pos.get("net_qty")),
            buy_average_price=_opt_float(raw_pos.get("buy_price")),
            sell_average_price=_opt_float(raw_pos.get("sell_price")),
            last_price=_opt_float(raw_pos.get("ltp")),
            realised_pnl=_opt_float(raw_pos.get("realised")),
            unrealised_pnl=_opt_float(raw_pos.get("unrealised")),
            total_pnl=_opt_float(raw_pos.get("pnl")),
            product_type=str(raw_pos.get("product")) if raw_pos.get("product") is not None else None,
        )

    def normalize_positions_payload(self, payload: Mapping[str, Any]) -> List[OpenPosition]:
        """Normalize the positions list from get_live_positions()."""
        raw_list = payload.get("positions") if isinstance(payload, Mapping) else None
        if not isinstance(raw_list, list):
            return []
        return [self.normalize_position(item) for item in raw_list if isinstance(item, Mapping)]

    def get_quote(
        self,
        symbol: str,
        *,
        exchange: str = "NSE",
        segment: str = "CM",
        token: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Read-only quote fetch using existing SmartAPI without auto-auth or auto-reconnect."""
        status_info = self.inspect_status()
        if not status_info["authenticated"]:
            return {
                "status": status_info["connection_state"],
                "quote": None,
                "reason": status_info["reason"],
            }
        raw = self._provider.get_quote(symbol, _allow_reconnect=False)
        quote = self.normalize_quote(raw, exchange=exchange, segment=segment, token=token)
        if quote.provenance.availability_status != "LIVE":
            return {
                "status": CapabilityState.UNAVAILABLE.value,
                "quote": quote,
                "reason": f"Angel One quote for {quote.instrument.trading_symbol} is {quote.provenance.availability_status}.",
            }
        if status_info["diagnostics"].get("freshness_status") == "STALE":
            return {
                "status": "STALE",
                "quote": quote,
                "reason": "Angel One quote returned, but feed freshness is STALE.",
            }
        return {
            "status": "SUCCESS",
            "quote": quote,
            "reason": "Angel One quote retrieved via read-only SmartAPI.",
        }

    def get_positions(self) -> Dict[str, Any]:
        """Read-only open positions fetch using existing SmartAPI without auto-auth or auto-reconnect."""
        status_info = self.inspect_status()
        if not status_info["authenticated"]:
            return {
                "status": status_info["connection_state"],
                "positions": [],
                "reason": status_info["reason"],
            }
        payload = self._provider.get_live_positions(_allow_reconnect=False)
        positions = self.normalize_positions_payload(payload)
        return {
            "status": "SUCCESS",
            "positions": positions,
            "reason": "Angel One open positions retrieved via read-only SmartAPI.",
        }

    def get_holdings(self) -> Dict[str, Any]:
        """Angel One SmartAPI holdings endpoint is not implemented; return explicit UNSUPPORTED."""
        return {
            "provider_id": self.provider_id.value,
            "status": CapabilityState.UNSUPPORTED.value,
            "holdings": [],
            "reason": "Angel One SmartAPI portfolio holdings capability is UNSUPPORTED in this adapter.",
        }

    def subscribe_quotes(
        self,
        symbols: Any,
        *,
        exchange: str = "NSE",
        resolved_tokens: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, Any]:
        """Subscribe resolved NSE tokens on the active Angel One WebSocket without auto-login."""
        status_info = self.inspect_status()
        if not status_info["authenticated"]:
            return {
                "ok": False,
                "rejected": True,
                "acknowledged": False,
                "reason": "SELECTED_BROKER_UNAUTHENTICATED",
            }
        if str(exchange or "NSE").strip().upper() != "NSE":
            return {
                "ok": False,
                "rejected": True,
                "acknowledged": False,
                "reason": f"UNSUPPORTED_EXCHANGE ({exchange})",
            }
        if self._ws_feed is None or not hasattr(self._ws_feed, "subscribe_tokens"):
            return {
                "ok": False,
                "rejected": True,
                "acknowledged": False,
                "reason": "WEBSOCKET_TRANSPORT_UNAVAILABLE",
            }
        tokens = [
            str((resolved_tokens or {}).get(sym) or (TOKEN_MAP.get(sym) or {}).get("token") or "").strip()
            for sym in symbols
        ]
        tokens = [t for t in tokens if t]
        if not tokens:
            return {
                "ok": False,
                "rejected": True,
                "acknowledged": False,
                "reason": "TOKEN_UNAVAILABLE",
            }
        try:
            sub_res = self._ws_feed.subscribe_tokens(tokens)
        except ValueError as exc:
            return {"ok": False, "rejected": True, "acknowledged": False, "reason": str(exc)}
        except Exception:
            return {"ok": False, "rejected": False, "acknowledged": False, "reason": "WEBSOCKET_DISCONNECTED"}
        corr_id = sub_res.get("correlation_id") if isinstance(sub_res, Mapping) else None
        return {
            "ok": True,
            "rejected": False,
            "acknowledged": False,
            "correlation_id": corr_id,
            "reason": "AWAITING_BROKER_ACK",
        }

    def unsubscribe_quotes(
        self,
        symbols: Any,
        *,
        exchange: str = "NSE",
        resolved_tokens: Optional[Mapping[str, str]] = None,
    ) -> Dict[str, Any]:
        """Unsubscribe resolved NSE tokens on the active Angel One WebSocket."""
        if self._ws_feed is None or not hasattr(self._ws_feed, "unsubscribe_tokens"):
            return {"ok": False, "unsubscribed": []}
        tokens = [
            str((resolved_tokens or {}).get(sym) or (TOKEN_MAP.get(sym) or {}).get("token") or "").strip()
            for sym in symbols
        ]
        tokens = [t for t in tokens if t]
        if not tokens:
            return {"ok": True, "unsubscribed": []}
        try:
            self._ws_feed.unsubscribe_tokens(tokens)
        except Exception:
            return {"ok": False, "unsubscribed": []}
        return {"ok": True, "unsubscribed": list(symbols)}
