"""Capability-aware unified read-only broker data service."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import date, datetime, timezone
from enum import Enum
import re
from typing import Any, Callable, Dict, Mapping, Optional, Union

from backend.app.brokers.capabilities import BrokerCapability, CapabilityState
from backend.app.brokers.contracts import ProviderId
from backend.app.brokers.registry import BrokerProviderRegistry, UnknownProviderError

_AMBIGUOUS_SYMBOL_RE = re.compile(r"[\s:,/;]")
_ALLOWED_POSITION_SEGMENTS = frozenset({"CASH", "FNO"})
# Operations whose adapter methods are explicitly implemented and safe for read-only
# verification while their live-provider capability state remains NOT_VERIFIED.
_IMPLEMENTED_UNVERIFIED_PORTFOLIO_OPS = frozenset(
    {
        (ProviderId.GROWW, BrokerCapability.PORTFOLIO_HOLDINGS),
        (ProviderId.GROWW, BrokerCapability.OPEN_POSITIONS),
    }
)


def _serialize_value(obj: Any) -> Any:
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if is_dataclass(obj):
        return {k: _serialize_value(v) for k, v in asdict(obj).items()}
    if isinstance(obj, (list, tuple)):
        return [_serialize_value(v) for v in obj]
    if isinstance(obj, dict):
        return {str(k): _serialize_value(v) for k, v in obj.items()}
    return obj


class UnifiedBrokerDataService:
    """
    Single capability-aware entry point for read-only broker data requests
    across Angel One, Groww, and Zerodha.
    """

    def __init__(
        self,
        registry: BrokerProviderRegistry,
        adapters: Mapping[ProviderId, Any],
        health_snapshot_provider: Optional[Callable[[], Mapping[str, Any]]] = None,
    ) -> None:
        self._registry = registry
        self._adapters = dict(adapters)
        self._health_snapshot_provider = health_snapshot_provider

    def _resolve_provider(self, provider_id: Union[ProviderId, str]):
        desc = self._registry.get(provider_id)
        adapter = self._adapters.get(desc.provider_id)
        if adapter is None:
            raise UnknownProviderError(f"No adapter registered for broker '{desc.provider_id.value}'.")
        return desc, adapter

    def _inspect_adapter_status(self, adapter: Any) -> Dict[str, Any]:
        if self._health_snapshot_provider is not None:
            try:
                return adapter.inspect_status(health_snapshot=self._health_snapshot_provider())
            except TypeError:
                return adapter.inspect_status()
        return adapter.inspect_status()

    @staticmethod
    def _envelope(
        *,
        provider_id: ProviderId,
        operation: str,
        status: str,
        data: Any,
        reason: str,
        capability_status: CapabilityState,
        status_info: Mapping[str, Any],
        provenance: Any = None,
    ) -> Dict[str, Any]:
        return {
            "provider_id": provider_id.value,
            "operation": operation,
            "status": status,
            "data": _serialize_value(data),
            "reason": reason,
            "capability_status": capability_status.value,
            "connection_state": status_info.get("connection_state", "NOT_CONFIGURED"),
            "authenticated": bool(status_info.get("authenticated", False)),
            "data_connected": bool(status_info.get("data_connected", False)),
            "provenance": _serialize_value(provenance),
            "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
            "order_execution_enabled": False,
        }

    def get_quote(
        self,
        provider_id: Union[ProviderId, str],
        *,
        symbol: str,
        exchange: str,
        segment: str,
        token: Optional[str] = None,
    ) -> Dict[str, Any]:
        clean_sym = str(symbol or "").strip().upper()
        clean_exch = str(exchange or "").strip().upper()
        clean_seg = str(segment or "").strip().upper()
        if not clean_sym or not clean_exch or not clean_seg:
            raise ValueError("symbol, exchange, and segment are all required for unambiguous quote lookup.")
        if _AMBIGUOUS_SYMBOL_RE.search(clean_sym):
            raise ValueError(f"Ambiguous symbol '{symbol}'; pass plain trading symbol plus exchange and segment.")

        desc, adapter = self._resolve_provider(provider_id)
        cap_state = self._registry.get_capability_state(desc.provider_id, BrokerCapability.LIVE_QUOTES)
        status_info = self._inspect_adapter_status(adapter)

        if cap_state is not CapabilityState.SUPPORTED:
            return self._envelope(
                provider_id=desc.provider_id,
                operation="quote",
                status=cap_state.value,
                data=None,
                reason=f"{desc.display_name} live_quotes capability is {cap_state.value}.",
                capability_status=cap_state,
                status_info=status_info,
            )

        if not status_info.get("authenticated"):
            return self._envelope(
                provider_id=desc.provider_id,
                operation="quote",
                status=str(status_info.get("connection_state") or "AUTH_REQUIRED"),
                data=None,
                reason=str(status_info.get("reason") or "Broker authentication required."),
                capability_status=cap_state,
                status_info=status_info,
            )

        result = adapter.get_quote(clean_sym, exchange=clean_exch, segment=clean_seg, token=token)
        quote = result.get("quote")
        provenance = getattr(quote, "provenance", None) if quote is not None else None
        res_status = str(result.get("status") or "UNAVAILABLE")
        res_reason = str(result.get("reason") or "")
        if res_status == "SUCCESS" and status_info.get("diagnostics", {}).get("freshness_status") == "STALE":
            res_status = "STALE"
            res_reason = "Quote retrieved, but feed freshness is STALE."
        return self._envelope(
            provider_id=desc.provider_id,
            operation="quote",
            status=res_status,
            data=quote,
            reason=res_reason,
            capability_status=cap_state,
            status_info=status_info,
            provenance=provenance,
        )

    def get_positions(
        self,
        provider_id: Union[ProviderId, str],
        *,
        segment: Optional[str] = None,
    ) -> Dict[str, Any]:
        desc, adapter = self._resolve_provider(provider_id)
        clean_segment: Optional[str] = None
        if segment is not None:
            candidate = str(segment).strip().upper()
            if candidate:
                if candidate not in _ALLOWED_POSITION_SEGMENTS:
                    raise ValueError(
                        f"Invalid positions segment '{segment}'. Allowed segments: CASH, FNO."
                    )
                clean_segment = candidate

        cap_state = self._registry.get_capability_state(desc.provider_id, BrokerCapability.OPEN_POSITIONS)
        status_info = self._inspect_adapter_status(adapter)
        allow_unverified = (
            cap_state is CapabilityState.NOT_VERIFIED
            and (desc.provider_id, BrokerCapability.OPEN_POSITIONS) in _IMPLEMENTED_UNVERIFIED_PORTFOLIO_OPS
        )

        if cap_state is not CapabilityState.SUPPORTED and not allow_unverified:
            return self._envelope(
                provider_id=desc.provider_id,
                operation="positions",
                status=cap_state.value,
                data={"positions": []},
                reason=f"{desc.display_name} open_positions capability is {cap_state.value}.",
                capability_status=cap_state,
                status_info=status_info,
            )

        if not status_info.get("authenticated"):
            return self._envelope(
                provider_id=desc.provider_id,
                operation="positions",
                status=cap_state.value if allow_unverified else str(status_info.get("connection_state") or "AUTH_REQUIRED"),
                data={"positions": []},
                reason=str(status_info.get("reason") or "Broker authentication required."),
                capability_status=cap_state,
                status_info=status_info,
            )

        if clean_segment is not None:
            try:
                result = adapter.get_positions(segment=clean_segment)
            except TypeError:
                result = adapter.get_positions()
        else:
            result = adapter.get_positions()
        positions = result.get("positions") or []
        return self._envelope(
            provider_id=desc.provider_id,
            operation="positions",
            status=str(result.get("status") or "UNAVAILABLE"),
            data={"positions": positions},
            reason=str(result.get("reason") or ""),
            capability_status=cap_state,
            status_info=status_info,
            provenance={
                "provider_id": desc.provider_id.value,
                "source": f"{desc.provider_id.value.upper()}_POSITIONS",
                "segment": clean_segment,
                "availability_status": "AVAILABLE" if result.get("status") == "SUCCESS" else "UNAVAILABLE",
                "received_timestamp": result.get("received_timestamp"),
            },
        )

    def get_holdings(self, provider_id: Union[ProviderId, str]) -> Dict[str, Any]:
        desc, adapter = self._resolve_provider(provider_id)
        cap_state = self._registry.get_capability_state(desc.provider_id, BrokerCapability.PORTFOLIO_HOLDINGS)
        status_info = self._inspect_adapter_status(adapter)
        allow_unverified = (
            cap_state is CapabilityState.NOT_VERIFIED
            and (desc.provider_id, BrokerCapability.PORTFOLIO_HOLDINGS) in _IMPLEMENTED_UNVERIFIED_PORTFOLIO_OPS
        )

        if cap_state is not CapabilityState.SUPPORTED and not allow_unverified:
            return self._envelope(
                provider_id=desc.provider_id,
                operation="holdings",
                status=cap_state.value,
                data={"holdings": []},
                reason=f"{desc.display_name} portfolio_holdings capability is {cap_state.value}.",
                capability_status=cap_state,
                status_info=status_info,
            )

        if not status_info.get("authenticated"):
            return self._envelope(
                provider_id=desc.provider_id,
                operation="holdings",
                status=cap_state.value if allow_unverified else str(status_info.get("connection_state") or "AUTH_REQUIRED"),
                data={"holdings": []},
                reason=str(status_info.get("reason") or "Broker authentication required."),
                capability_status=cap_state,
                status_info=status_info,
            )

        result = adapter.get_holdings()
        holdings = result.get("holdings") or []
        return self._envelope(
            provider_id=desc.provider_id,
            operation="holdings",
            status=str(result.get("status") or "UNAVAILABLE"),
            data={"holdings": holdings},
            reason=str(result.get("reason") or ""),
            capability_status=cap_state,
            status_info=status_info,
            provenance={
                "provider_id": desc.provider_id.value,
                "source": f"{desc.provider_id.value.upper()}_HOLDINGS",
                "availability_status": "AVAILABLE" if result.get("status") == "SUCCESS" else "UNAVAILABLE",
                "received_timestamp": result.get("received_timestamp"),
            },
        )
