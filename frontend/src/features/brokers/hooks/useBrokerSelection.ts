import { useBrokerStore } from '../stores/useBrokerStore';

export function useBrokerSelection() {
  const selectedBroker = useBrokerStore(
    (s) =>
      s.statusPayload?.market_data_routing?.status?.selected_broker ??
      s.statusPayload?.preferences?.market_data ??
      null,
  );
  const routingStatus = useBrokerStore((s) => s.statusPayload?.market_data_routing?.status ?? null);
  const preferenceError = useBrokerStore((s) => s.preferenceError);
  const updateBrokerPreference = useBrokerStore((s) => s.updateBrokerPreference);

  return { selectedBroker, routingStatus, preferenceError, updateBrokerPreference };
}
