import { useBrokerStore } from '../stores/useBrokerStore';

export function useSymbolCoverage() {
  const coveragePayload = useBrokerStore((s) => s.coveragePayload);
  const coverageState = useBrokerStore((s) => s.coverageState);
  const coverageError = useBrokerStore((s) => s.coverageError);
  const coverageStale = useBrokerStore((s) => s.coverageStale);
  const subscriptionError = useBrokerStore((s) => s.subscriptionError);
  const subscriptionFeedback = useBrokerStore((s) => s.subscriptionFeedback);
  const subscriptionBusy = useBrokerStore((s) => s.subscriptionBusy);
  const fetchSymbolCoverage = useBrokerStore((s) => s.fetchSymbolCoverage);
  const requestSymbolSubscriptions = useBrokerStore((s) => s.requestSymbolSubscriptions);
  const unsubscribeSymbol = useBrokerStore((s) => s.unsubscribeSymbol);

  return {
    coveragePayload,
    coverageState,
    coverageError,
    coverageStale,
    subscriptionError,
    subscriptionFeedback,
    subscriptionBusy,
    fetchSymbolCoverage,
    requestSymbolSubscriptions,
    unsubscribeSymbol,
  };
}
