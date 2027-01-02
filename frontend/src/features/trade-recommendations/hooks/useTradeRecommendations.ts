import { useCallback, useEffect, useRef, useState } from 'react';
import { useBrokerStore } from '../../brokers/stores/useBrokerStore';
import type { AsyncStatus } from '../../../types';
import { tradeRecommendationsApi } from '../api/tradeRecommendationsApi';
import type {
  EquityRecommendationDetail,
  EquityRecommendationsPayload,
  NiftyRecommendationsPayload,
} from '../types/recommendations';

export type EquitySearchStatus =
  | 'IDLE'
  | 'FOUND'
  | 'NOT_IN_EVALUATED_UNIVERSE'
  | 'DATA_UNAVAILABLE'
  | 'SEARCH_ERROR';

export function useTradeRecommendations() {
  const statusPayload = useBrokerStore((s) => s.statusPayload);
  const fetchBrokersStatus = useBrokerStore((s) => s.fetchBrokersStatus);

  const [niftyData, setNiftyData] = useState<NiftyRecommendationsPayload | null>(null);
  const [equityData, setEquityData] = useState<EquityRecommendationsPayload | null>(null);
  const [includeWalkforward, setIncludeWalkforward] = useState(false);
  const [loadState, setLoadState] = useState<AsyncStatus>('idle');
  const [error, setError] = useState<string | null>(null);

  const [searchTerm, setSearchTerm] = useState('');
  const [searchResults, setSearchResults] = useState<readonly EquityRecommendationDetail[]>([]);
  const [searchStatus, setSearchStatus] = useState<EquitySearchStatus>('IDLE');
  const [searchMatchCount, setSearchMatchCount] = useState(0);
  const [searchLoading, setSearchLoading] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);

  const reqSeqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const searchReqSeqRef = useRef(0);
  const searchAbortRef = useRef<AbortController | null>(null);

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

  useEffect(() => {
    const trimmed = searchTerm.trim();
    searchAbortRef.current?.abort();

    if (!trimmed) {
      searchReqSeqRef.current += 1;
      setSearchResults([]);
      setSearchStatus('IDLE');
      setSearchMatchCount(0);
      setSearchLoading(false);
      setSearchError(null);
      return;
    }

    const seq = searchReqSeqRef.current + 1;
    searchReqSeqRef.current = seq;
    const controller = new AbortController();
    searchAbortRef.current = controller;
    setSearchLoading(true);
    setSearchError(null);

    const timer = window.setTimeout(async () => {
      try {
        const res = await tradeRecommendationsApi.getEquityRecommendations({
          limit: 20,
          includeWalkforward: false,
          search: trimmed,
          signal: controller.signal,
        });
        if (searchReqSeqRef.current !== seq || controller.signal.aborted) {
          return;
        }
        const rawStatus = String(res.search_status ?? '').toUpperCase();
        if (
          rawStatus !== 'FOUND' &&
          rawStatus !== 'NOT_IN_EVALUATED_UNIVERSE' &&
          rawStatus !== 'DATA_UNAVAILABLE'
        ) {
          setSearchResults([]);
          setSearchStatus('SEARCH_ERROR');
          setSearchMatchCount(0);
          setSearchError(
            'Backend did not return full-universe search results. Restart the TradeLens runtime to activate updated search support.',
          );
          setSearchLoading(false);
          return;
        }
        const matches = res.search_results ?? [];
        const nextStatus: EquitySearchStatus = rawStatus;
        setSearchResults(matches);
        setSearchStatus(nextStatus);
        setSearchMatchCount(typeof res.search_match_count === 'number' ? res.search_match_count : matches.length);
        setSearchLoading(false);
      } catch (err) {
        if (searchReqSeqRef.current !== seq || controller.signal.aborted) {
          return;
        }
        const msg = err instanceof Error ? err.message : 'Search request failed.';
        setSearchResults([]);
        setSearchStatus('SEARCH_ERROR');
        setSearchMatchCount(0);
        setSearchError(msg);
        setSearchLoading(false);
      }
    }, 200);

    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [searchTerm]);

  const clearSearch = useCallback(() => {
    setSearchTerm('');
  }, []);

  return {
    routingStatus: statusPayload?.market_data_routing?.status ?? null,
    niftyData,
    equityData,
    includeWalkforward,
    runHistoricalValidation: () => setIncludeWalkforward(true),
    loadState,
    error,
    refresh: () => loadAll(),
    searchTerm,
    setSearchTerm,
    searchResults,
    searchStatus,
    searchMatchCount,
    searchLoading,
    searchError,
    clearSearch,
  };
}
