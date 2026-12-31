import type { OpportunityLifecycleResponse } from '../../../types';
import { apiRequest } from '../apiClient';

export const opportunityApi = {
  getOpportunityLifecycle(
    params: {
      state?: string;
      symbol?: string;
      limit?: number;
      offset?: number;
      signal?: AbortSignal;
    } = {},
  ): Promise<OpportunityLifecycleResponse> {
    const qs = new URLSearchParams();
    if (params.state) qs.set('state', params.state);
    if (params.symbol) qs.set('symbol', params.symbol);
    if (params.limit !== undefined) qs.set('limit', String(params.limit));
    if (params.offset !== undefined) qs.set('offset', String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return apiRequest<OpportunityLifecycleResponse>(`/api/opportunities/lifecycle${suffix}`, {
      signal: params.signal,
    });
  },
};
