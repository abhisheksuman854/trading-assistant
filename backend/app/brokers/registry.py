"""Deterministic, side-effect-free broker provider registry."""

from __future__ import annotations

from typing import Dict, Mapping, Tuple, Union

from backend.app.brokers.capabilities import (
    ANGEL_ONE_DESCRIPTOR,
    GROWW_DESCRIPTOR,
    ZERODHA_DESCRIPTOR,
    BrokerCapability,
    BrokerProviderDescriptor,
    CapabilityState,
)
from backend.app.brokers.contracts import ProviderId


class DuplicateProviderError(ValueError):
    """Raised when attempting to register a provider ID that is already registered."""


class UnknownProviderError(KeyError):
    """Raised when looking up a provider ID that is not registered."""


def _coerce_provider_id(provider_id: Union[ProviderId, str]) -> ProviderId:
    if isinstance(provider_id, ProviderId):
        return provider_id
    clean = str(provider_id or "").strip().lower()
    try:
        return ProviderId(clean)
    except ValueError as exc:
        raise UnknownProviderError(f"Unknown broker provider ID: {provider_id!r}") from exc


class BrokerProviderRegistry:
    """In-memory registry of declared broker descriptors. Performs zero network or auth operations."""

    def __init__(self) -> None:
        self._providers: Dict[ProviderId, BrokerProviderDescriptor] = {}

    def register(self, descriptor: BrokerProviderDescriptor) -> None:
        if descriptor.provider_id in self._providers:
            raise DuplicateProviderError(
                f"Broker provider '{descriptor.provider_id.value}' is already registered."
            )
        self._providers[descriptor.provider_id] = descriptor

    def get(self, provider_id: Union[ProviderId, str]) -> BrokerProviderDescriptor:
        pid = _coerce_provider_id(provider_id)
        if pid not in self._providers:
            raise UnknownProviderError(f"Broker provider '{pid.value}' is not registered.")
        return self._providers[pid]

    def list_providers(self) -> Tuple[BrokerProviderDescriptor, ...]:
        return tuple(self._providers[pid] for pid in sorted(self._providers, key=lambda p: p.value))

    def get_capabilities(
        self, provider_id: Union[ProviderId, str]
    ) -> Mapping[BrokerCapability, CapabilityState]:
        return self.get(provider_id).capabilities

    def get_capability_state(
        self,
        provider_id: Union[ProviderId, str],
        capability: BrokerCapability,
    ) -> CapabilityState:
        caps = self.get_capabilities(provider_id)
        return caps.get(capability, CapabilityState.NOT_VERIFIED)


def build_default_broker_registry() -> BrokerProviderRegistry:
    """Create the default read-only multi-broker registry with Angel One, Groww, and Zerodha."""
    registry = BrokerProviderRegistry()
    registry.register(ANGEL_ONE_DESCRIPTOR)
    registry.register(GROWW_DESCRIPTOR)
    registry.register(ZERODHA_DESCRIPTOR)
    return registry
