import { brokerApi } from '../../../services/api/endpoints/brokerApi';
import { marketDataApi } from '../../../services/api/endpoints/marketDataApi';
import type {
  BrokersStatusResponse,
  MarketIntelligenceResponse,
  ScanResponse,
} from '../../../types';

export const marketIntelligenceApi = {
  getBrokersStatus(signal?: AbortSignal): Promise<BrokersStatusResponse> {
    return brokerApi.getBrokersStatus(signal);
  },

  getScan(signal?: AbortSignal): Promise<ScanResponse> {
    return marketDataApi.getScan(signal);
  },

  getPublicEodIntelligence(params: {
    source?: string;
    date?: string;
    limit?: number;
    signal?: AbortSignal;
  }): Promise<MarketIntelligenceResponse> {
    return marketDataApi.getMarketIntelligence(params);
  },
};
