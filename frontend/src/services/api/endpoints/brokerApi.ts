import type {
  BrokersStatusResponse,
  SubscriptionActionResponse,
  SubscriptionsResponse,
  SymbolCoverageResponse,
} from '../../../types';
import { apiRequest } from '../apiClient';

export const brokerApi = {
  getBrokersStatus(signal?: AbortSignal): Promise<BrokersStatusResponse> {
    return apiRequest<BrokersStatusResponse>('/api/brokers/status', { signal });
  },

  getSymbolCoverage(
    params: { symbols?: readonly string[]; exchange?: string; signal?: AbortSignal } = {},
  ): Promise<SymbolCoverageResponse> {
    const qs = new URLSearchParams();
    if (params.symbols && params.symbols.length > 0) {
      qs.set('symbols', params.symbols.join(','));
    }
    if (params.exchange) {
      qs.set('exchange', params.exchange);
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return apiRequest<SymbolCoverageResponse>(`/api/brokers/symbol-coverage${suffix}`, {
      signal: params.signal,
    });
  },

  getSubscriptions(signal?: AbortSignal): Promise<SubscriptionsResponse> {
    return apiRequest<SubscriptionsResponse>('/api/brokers/subscriptions', {
      ownerAuth: true,
      signal,
    });
  },

  setBrokerPreference(
    purpose: string,
    providerId: string | null,
    signal?: AbortSignal,
  ): Promise<BrokersStatusResponse> {
    return apiRequest<BrokersStatusResponse>('/api/brokers/preferences', {
      method: 'POST',
      ownerAuth: true,
      body: { purpose, provider_id: providerId || null },
      signal,
    });
  },

  requestSubscriptions(
    symbols: readonly string[],
    exchange = 'NSE',
    signal?: AbortSignal,
  ): Promise<SubscriptionActionResponse> {
    return apiRequest<SubscriptionActionResponse>('/api/brokers/subscriptions', {
      method: 'POST',
      ownerAuth: true,
      body: { symbols, exchange },
      signal,
    });
  },

  unsubscribeSymbols(
    symbols: readonly string[],
    exchange = 'NSE',
    signal?: AbortSignal,
  ): Promise<SubscriptionActionResponse> {
    return apiRequest<SubscriptionActionResponse>('/api/brokers/subscriptions/unsubscribe', {
      method: 'POST',
      ownerAuth: true,
      body: { symbols, exchange },
      signal,
    });
  },
};
