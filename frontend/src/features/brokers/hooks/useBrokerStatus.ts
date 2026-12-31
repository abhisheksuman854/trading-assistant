import { useBrokerStore } from '../stores/useBrokerStore';

export function useBrokerStatus() {
  const statusPayload = useBrokerStore((s) => s.statusPayload);
  const statusState = useBrokerStore((s) => s.statusState);
  const statusError = useBrokerStore((s) => s.statusError);
  const fetchBrokersStatus = useBrokerStore((s) => s.fetchBrokersStatus);

  return { statusPayload, statusState, statusError, fetchBrokersStatus };
}
