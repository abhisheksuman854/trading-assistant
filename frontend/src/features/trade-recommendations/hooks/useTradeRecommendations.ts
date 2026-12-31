import { useCallback, useEffect, useRef, useState } from 'react';
import { useBrokerStore } from '../../brokers/stores/useBrokerStore';
import type { AsyncStatus } from '../../../types';
import { tradeRecommendationsApi } from '../api/tradeRecommendationsApi';
import type {
  EquityRecommendationsPayload,
  NiftyRecommendationsPayload,
} from '../types/recommendations';

export function useTradeRecommendations() {
  const statusPayload = useBrokerStore((s) => s.statusPayload);
  const fetchBrokersStatus = useBrokerStore((s) => s.fetchBrokersStatus);

  const [niftyData, setNiftyData] = useState<NiftyRecommendationsPayload | null>(null);
  const [equityData, setEquityData] = useState<EquityRecommendationsPayload | null>(null);
  const [includeWalkforward, setIncludeWalkforward] = useState(false);
  const [loadState, setLoadState] = useState<AsyncStatus>('idle');
  const [error, setError] = useState<string | null>(null);

  const reqSeqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  const loadAll = useCallback(
    async (opts?: { includeWf?: boolean }) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      const seq = reqSeqRef.current + 1;
      reqSeqRef.current = seq;
      const wf = opts?.includeWf ?? includeWalkforward;

      setLoadState('loading');
      setError(null);

      try {
        const [, niftyRes, eqRes] = await Promise.all([
          fetchBrokersStatus(controller.signal),
          tradeRecommendationsApi.getNiftyRecommendations('ALL', controller.signal),
          tradeRecommendationsApi.getEquityRecommendations({
            limit: 20,
            includeWalkforward: wf,
            signal: controller.signal,
          }),
        ]);

        if (reqSeqRef.current !== seq || controller.signal.aborted) {
          return;
        }

        setNiftyData(niftyRes);
        setEquityData(eqRes);
        setLoadState('success');
      } catch (err) {
        if (reqSeqRef.current !== seq || controller.signal.aborted) {
          return;
        }
        const msg = err instanceof Error ? err.message : 'Unable to load trade recommendations.';
        setError(msg);
        setLoadState('error');
      }
    },
    [includeWalkforward, fetchBrokersStatus],
  );

  useEffect(() => {
    void loadAll();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadAll]);

  return {
    routingStatus: statusPayload?.market_data_routing?.status ?? null,
    niftyData,
    equityData,
    includeWalkforward,
    runHistoricalValidation: () => setIncludeWalkforward(true),
    loadState,
    error,
    refresh: () => loadAll(),
  };
}
