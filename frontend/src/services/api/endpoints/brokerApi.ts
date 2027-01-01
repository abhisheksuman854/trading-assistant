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

  verifyOwnerSecret(secret: string, signal?: AbortSignal): Promise<Record<string, unknown>> {
    return apiRequest<Record<string, unknown>>('/api/admin/research/status', {
      method: 'GET',
      headers: { 'X-TradeLens-Owner-Secret': secret },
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

  connectProvider(providerId: string): Promise<Record<string, unknown>> {
    if (providerId === 'angel_one') {
      return apiRequest<Record<string, unknown>>('/api/broker/authenticate', {
        method: 'POST',
        ownerAuth: true,
        body: {},
      });
    }
    if (providerId === 'groww') {
      return apiRequest<Record<string, unknown>>('/api/brokers/groww/authenticate', {
        method: 'POST',
        ownerAuth: true,
        body: {},
      });
    }
    return Promise.reject(new Error(`Explicit connect is unavailable for ${providerId}.`));
  },

  disconnectProvider(providerId: string): Promise<Record<string, unknown>> {
    if (providerId === 'angel_one') {
      return apiRequest<Record<string, unknown>>('/api/broker/logout', {
        method: 'POST',
        ownerAuth: true,
        body: {},
      });
    }
    if (providerId === 'groww') {
      return apiRequest<Record<string, unknown>>('/api/brokers/groww/logout', {
        method: 'POST',
        ownerAuth: true,
        body: {},
      });
    }
    if (providerId === 'zerodha') {
      return apiRequest<Record<string, unknown>>('/api/brokers/zerodha/logout', {
        method: 'POST',
        ownerAuth: true,
        body: { revoke_broker_session: false },
      });
    }
    return Promise.reject(new Error(`Explicit disconnect is unavailable for ${providerId}.`));
  },
};
