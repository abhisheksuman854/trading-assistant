import { opportunityApi } from '../../../services/api/endpoints/opportunityApi';
import { recommendationApi } from '../../../services/api/endpoints/recommendationApi';
import type {
  EquityRecommendationsResponse,
  OpportunityLifecycleResponse,
} from '../../../types';

export const opportunityScannerApi = {
  getLifecycleOpportunities(params: {
    state?: string;
    symbol?: string;
    limit?: number;
    offset?: number;
    signal?: AbortSignal;
  }): Promise<OpportunityLifecycleResponse> {
    return opportunityApi.getOpportunityLifecycle(params);
  },

  getEquityRecommendations(params: {
    limit?: number;
    includeWalkforward?: boolean;
    signal?: AbortSignal;
  }): Promise<EquityRecommendationsResponse> {
    return recommendationApi.getEquityRecommendations(params);
  },
};
