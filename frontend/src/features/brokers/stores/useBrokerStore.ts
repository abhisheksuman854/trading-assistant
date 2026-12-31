import { create } from 'zustand';
import { brokerApi } from '../../../services/api/endpoints/brokerApi';
import type {
  AsyncStatus,
  BrokersStatusResponse,
  SubscriptionActionResponse,
  SymbolCoverageResponse,
} from '../../../types';

export interface BrokerStoreState {
  statusPayload: BrokersStatusResponse | null;
  statusState: AsyncStatus;
  statusError: string | null;
  coveragePayload: SymbolCoverageResponse | null;
  coverageState: AsyncStatus;
  coverageError: string | null;
  coverageBroker: string | null;
  coverageStale: boolean;
  preferenceError: string | null;
  subscriptionError: string | null;
  actionError: string | null;
  actionBusy: boolean;
  lastRefreshedUtc: string | null;
  statusSeq: number;
  coverageSeq: number;
  preferenceSeq: number;
  fetchBrokersStatus: (signal?: AbortSignal) => Promise<BrokersStatusResponse | null>;
  fetchSymbolCoverage: (opts?: {
    symbols?: readonly string[];
    exchange?: string;
    expectedBroker?: string | null;
    signal?: AbortSignal;
  }) => Promise<SymbolCoverageResponse | null>;
  updateBrokerPreference: (purpose: string, providerId: string | null) => Promise<boolean>;
  connectProvider: (providerId: string) => Promise<boolean>;
  disconnectProvider: (providerId: string) => Promise<boolean>;
  requestSymbolSubscriptions: (symbols: readonly string[], exchange?: string) => Promise<SubscriptionActionResponse | null>;
  unsubscribeSymbol: (symbol: string, exchange?: string) => Promise<SubscriptionActionResponse | null>;
  reset: () => void;
}

export const useBrokerStore = create<BrokerStoreState>((set, get) => ({
  statusPayload: null,
  statusState: 'idle',
  statusError: null,
  coveragePayload: null,
  coverageState: 'idle',
  coverageError: null,
  coverageBroker: null,
  coverageStale: false,
  preferenceError: null,
  subscriptionError: null,
  actionError: null,
  actionBusy: false,
  lastRefreshedUtc: null,
  statusSeq: 0,
  coverageSeq: 0,
  preferenceSeq: 0,

  fetchBrokersStatus: async (signal) => {
    const seq = get().statusSeq + 1;
    set({ statusSeq: seq, statusState: 'loading', statusError: null });
    try {
      const payload = await brokerApi.getBrokersStatus(signal);
      if (get().statusSeq !== seq) return null;
      set({
        statusPayload: payload,
        statusState: 'success',
        statusError: null,
        lastRefreshedUtc: payload.evaluated_at_utc ?? new Date().toISOString(),
      });
      return payload;
    } catch (err) {
      if (get().statusSeq !== seq) return null;
      const msg = err instanceof Error ? err.message : 'Unable to load broker status.';
      set({ statusState: 'error', statusError: msg });
      return null;
    }
  },

  fetchSymbolCoverage: async (opts = {}) => {
    const seq = get().coverageSeq + 1;
    set({ coverageSeq: seq, coverageState: 'loading', coverageError: null });
    try {
      const cov = await brokerApi.getSymbolCoverage({
        symbols: opts.symbols,
        exchange: opts.exchange,
        signal: opts.signal,
      });
      if (get().coverageSeq !== seq) return null;
      set({
        coveragePayload: cov,
        coverageState: 'success',
        coverageError: null,
        coverageBroker: cov.selected_broker ?? null,
        coverageStale: false,
      });
      return cov;
    } catch (err) {
      if (get().coverageSeq !== seq) return null;
      const msg = err instanceof Error ? err.message : 'Unable to load symbol coverage.';
      const expectedBroker = opts.expectedBroker;
      const hasMatchingPrior =
        get().coveragePayload !== null &&
        (expectedBroker === undefined || get().coverageBroker === (expectedBroker ?? null));
      set({
        coverageState: 'error',
        coverageError: msg,
        coverageStale: hasMatchingPrior,
        coveragePayload: hasMatchingPrior ? get().coveragePayload : null,
      });
      return null;
    }
  },

  updateBrokerPreference: async (purpose, providerId) => {
    if (!purpose) return false;
    const seq = get().preferenceSeq + 1;
    set({ preferenceSeq: seq, preferenceError: null });
    try {
      const updated = await brokerApi.setBrokerPreference(purpose, providerId);
      if (get().preferenceSeq !== seq) return false;
      set({ statusPayload: updated, statusState: 'success', preferenceError: null });
      if (purpose === 'market_data') {
        const confirmedBroker =
          updated.market_data_routing?.status?.selected_broker ??
          updated.preferences?.market_data ??
          (providerId || null);
        await get().fetchSymbolCoverage({ expectedBroker: confirmedBroker });
      }
      return true;
    } catch (err) {
      if (get().preferenceSeq !== seq) return false;
      const msg = err instanceof Error ? err.message : 'Unable to save broker preference.';
      set({ preferenceError: msg });
      return false;
    }
  },

  connectProvider: async (providerId) => {
    if (!providerId || get().actionBusy) return false;
    set({ actionBusy: true, actionError: null });
    try {
      await brokerApi.connectProvider(providerId);
      set({ actionBusy: false });
      await get().fetchBrokersStatus();
      return true;
    } catch (err) {
      const msg = err instanceof Error ? err.message : `Unable to connect ${providerId}.`;
      set({ actionBusy: false, actionError: msg });
      return false;
    }
  },

  disconnectProvider: async (providerId) => {
    if (!providerId || get().actionBusy) return false;
    set({ actionBusy: true, actionError: null });
    try {
      await brokerApi.disconnectProvider(providerId);
      set({ actionBusy: false });
      await get().fetchBrokersStatus();
      return true;
    } catch (err) {
      const msg = err instanceof Error ? err.message : `Unable to disconnect ${providerId}.`;
      set({ actionBusy: false, actionError: msg });
      return false;
    }
  },

  requestSymbolSubscriptions: async (symbols, exchange = 'NSE') => {
    set({ subscriptionError: null });
    try {
      const res = await brokerApi.requestSubscriptions(symbols, exchange);
      await get().fetchSymbolCoverage();
      return res;
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to subscribe symbols.';
      set({ subscriptionError: msg });
      return null;
    }
  },

  unsubscribeSymbol: async (symbol, exchange = 'NSE') => {
    set({ subscriptionError: null });
    try {
      const res = await brokerApi.unsubscribeSymbols([symbol], exchange);
      await get().fetchSymbolCoverage();
      return res;
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to unsubscribe symbol.';
      set({ subscriptionError: msg });
      return null;
    }
  },

  reset: () =>
    set({
      statusPayload: null,
      statusState: 'idle',
      statusError: null,
      coveragePayload: null,
      coverageState: 'idle',
      coverageError: null,
      coverageBroker: null,
      coverageStale: false,
      preferenceError: null,
      subscriptionError: null,
      actionError: null,
      actionBusy: false,
      lastRefreshedUtc: null,
      statusSeq: 0,
      coverageSeq: 0,
      preferenceSeq: 0,
    }),
}));
