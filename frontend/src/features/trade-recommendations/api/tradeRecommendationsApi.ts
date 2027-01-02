import { brokerApi } from '../../../services/api/endpoints/brokerApi';
import { marketDataApi } from '../../../services/api/endpoints/marketDataApi';
import { recommendationApi } from '../../../services/api/endpoints/recommendationApi';
import type { BrokersStatusResponse, ScanResponse } from '../../../types';
import type {
  EquityRecommendationsPayload,
  NiftyRecommendationsPayload,
} from '../types/recommendations';

export const tradeRecommendationsApi = {
  getBrokersStatus(signal?: AbortSignal): Promise<BrokersStatusResponse> {
    return brokerApi.getBrokersStatus(signal);
  },

  getNiftyRecommendations(
    horizon: 'ALL' | 'INTRADAY' | 'SWING' = 'ALL',
    signal?: AbortSignal,
  ): Promise<NiftyRecommendationsPayload> {
    return recommendationApi.getNiftyRecommendations(
      horizon,
      signal,
    ) as unknown as Promise<NiftyRecommendationsPayload>;
  },

  getEquityRecommendations(params: {
    limit?: number;
    includeWalkforward?: boolean;
    search?: string;
    signal?: AbortSignal;
  }): Promise<EquityRecommendationsPayload> {
    return recommendationApi.getEquityRecommendations(
      params,
    ) as unknown as Promise<EquityRecommendationsPayload>;
  },

  getScan(signal?: AbortSignal): Promise<ScanResponse> {
    return marketDataApi.getScan(signal);
  },
};
