import type { EquityRecommendationsResponse, NiftyRecommendationsResponse } from '../../../types';
import { apiRequest } from '../apiClient';

export const recommendationApi = {
  getNiftyRecommendations(
    horizon: 'ALL' | 'INTRADAY' | 'SWING' = 'ALL',
    signal?: AbortSignal,
  ): Promise<NiftyRecommendationsResponse> {
    return apiRequest<NiftyRecommendationsResponse>(
      `/api/recommendations/nifty?horizon=${encodeURIComponent(horizon)}`,
      { signal },
    );
  },

  getEquityRecommendations(
    params: {
      source?: string;
      limit?: number;
      includeWalkforward?: boolean;
      search?: string;
      signal?: AbortSignal;
    } = {},
  ): Promise<EquityRecommendationsResponse> {
    const qs = new URLSearchParams();
    if (params.source) qs.set('source', params.source);
    if (params.limit !== undefined) qs.set('limit', String(params.limit));
    if (params.includeWalkforward !== undefined) {
      qs.set('include_walkforward', params.includeWalkforward ? '1' : '0');
    }
    const trimmedSearch = params.search?.trim();
    if (trimmedSearch) {
      qs.set('search', trimmedSearch);
    }
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return apiRequest<EquityRecommendationsResponse>(`/api/recommendations/equities${suffix}`, {
      signal: params.signal,
    });
  },
};
