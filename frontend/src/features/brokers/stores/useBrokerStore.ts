import { create } from 'zustand';
import { useAppStore } from '../../../stores/useAppStore';
import { TradeLensApiError } from '../../../services/api/apiTypes';
import { brokerApi } from '../../../services/api/endpoints/brokerApi';
import { resetAuthProviders } from '../../../services/api/interceptors/requestInterceptor';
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
  subscriptionFeedback: string | null;
  subscriptionBusy: boolean;
  actionError: string | null;
  actionBusy: boolean;
  lastRefreshedUtc: string | null;
  statusSeq: number;
  coverageSeq: number;
  preferenceSeq: number;
  subscriptionSeq: number;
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
  subscriptionFeedback: null,
  subscriptionBusy: false,
  actionError: null,
  actionBusy: false,
  lastRefreshedUtc: null,
  statusSeq: 0,
  coverageSeq: 0,
  preferenceSeq: 0,
  subscriptionSeq: 0,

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
      if (
        err instanceof TradeLensApiError &&
        (err.status === 401 || err.reasonCode === 'OWNER_AUTH_REQUIRED')
      ) {
        resetAuthProviders();
        const prev = useAppStore.getState().ownerAuthStatus;
        useAppStore.getState().setOwnerAuthStatus(prev === 'authorized' ? 'expired' : 'required');
      }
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
    const cleanSymbols = Array.from(
      new Set(symbols.map((s) => s.trim().toUpperCase()).filter(Boolean)),
    );
    if (cleanSymbols.length === 0) {
      set({ subscriptionError: 'Enter at least one NSE symbol (e.g. TCS, INFY) before clicking Subscribe.' });
      return null;
    }
    if (get().subscriptionBusy) return null;
    const seq = get().subscriptionSeq + 1;
    set({
      subscriptionSeq: seq,
      subscriptionBusy: true,
      subscriptionError: null,
      subscriptionFeedback: null,
    });
    try {
      const res = await brokerApi.requestSubscriptions(cleanSymbols, exchange);
      if (get().subscriptionSeq !== seq) return null;
      const results = Array.isArray(res.results) ? res.results : [];
      const summaryTxt = results
        .map((r) => `${r.symbol}: ${r.state}${r.reason ? ` (${r.reason})` : ''}`)
        .join(' · ');
      const feedback = summaryTxt || res.reason || 'Subscription request processed.';
      set({
        subscriptionBusy: false,
        subscriptionFeedback: res.ok ? feedback : null,
        subscriptionError: res.ok ? null : feedback,
      });
      await get().fetchSymbolCoverage({ expectedBroker: res.selected_broker ?? null });
      return res;
    } catch (err) {
      if (get().subscriptionSeq !== seq) return null;
      const msg = err instanceof Error ? err.message : 'Unable to subscribe symbols.';
      set({ subscriptionBusy: false, subscriptionError: msg, subscriptionFeedback: null });
      return null;
    }
  },

  unsubscribeSymbol: async (symbol, exchange = 'NSE') => {
    const cleanSymbol = symbol.trim().toUpperCase();
    if (!cleanSymbol || get().subscriptionBusy) return null;
    const seq = get().subscriptionSeq + 1;
    set({
      subscriptionSeq: seq,
      subscriptionBusy: true,
      subscriptionError: null,
      subscriptionFeedback: null,
    });
    try {
      const res = await brokerApi.unsubscribeSymbols([cleanSymbol], exchange);
      if (get().subscriptionSeq !== seq) return null;
      const preserved =
        res.preserved_baseline && res.preserved_baseline.length > 0
          ? ` Baseline preserved: ${res.preserved_baseline.join(', ')}.`
          : '';
      const feedback = res.ok
        ? `Unsubscribed ${cleanSymbol}.${preserved}`
        : (res.reason || `Unable to unsubscribe ${cleanSymbol}.`);
      set({
        subscriptionBusy: false,
        subscriptionFeedback: res.ok ? feedback : null,
        subscriptionError: res.ok ? null : feedback,
      });
      await get().fetchSymbolCoverage({ expectedBroker: res.selected_broker ?? null });
      return res;
    } catch (err) {
      if (get().subscriptionSeq !== seq) return null;
      const msg = err instanceof Error ? err.message : 'Unable to unsubscribe symbol.';
      set({ subscriptionBusy: false, subscriptionError: msg, subscriptionFeedback: null });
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
      subscriptionFeedback: null,
      subscriptionBusy: false,
      actionError: null,
      actionBusy: false,
      lastRefreshedUtc: null,
      statusSeq: 0,
      coverageSeq: 0,
      preferenceSeq: 0,
      subscriptionSeq: 0,
    }),
}));
