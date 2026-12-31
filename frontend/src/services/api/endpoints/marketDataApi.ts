import type { HealthResponse, MarketIntelligenceResponse, ScanResponse } from '../../../types';
import { apiRequest } from '../apiClient';

export const marketDataApi = {
  getHealth(signal?: AbortSignal): Promise<HealthResponse> {
    return apiRequest<HealthResponse>('/api/health', { signal });
  },

  getScan(signal?: AbortSignal): Promise<ScanResponse> {
    return apiRequest<ScanResponse>('/api/scan', { signal });
  },

  getMarketIntelligence(
    params: { source?: string; date?: string; limit?: number; signal?: AbortSignal } = {},
  ): Promise<MarketIntelligenceResponse> {
    const qs = new URLSearchParams();
    if (params.source) qs.set('source', params.source);
    if (params.date) qs.set('date', params.date);
    if (params.limit !== undefined) qs.set('limit', String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return apiRequest<MarketIntelligenceResponse>(`/api/public-eod/intelligence${suffix}`, {
      signal: params.signal,
    });
  },
};
