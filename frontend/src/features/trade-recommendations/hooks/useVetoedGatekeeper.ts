import { useCallback, useEffect, useRef, useState } from 'react';
import type { AsyncStatus, ScanResponse } from '../../../types';
import { tradeRecommendationsApi } from '../api/tradeRecommendationsApi';
import type {
  EquityRecommendationsPayload,
  NiftyRecommendationsPayload,
} from '../types/recommendations';

export function useVetoedGatekeeper() {
  const [scanData, setScanData] = useState<ScanResponse | null>(null);
  const [equityData, setEquityData] = useState<EquityRecommendationsPayload | null>(null);
  const [niftyData, setNiftyData] = useState<NiftyRecommendationsPayload | null>(null);
  const [loadState, setLoadState] = useState<AsyncStatus>('idle');
  const [error, setError] = useState<string | null>(null);

  const reqSeqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  const loadGatekeeper = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    const seq = reqSeqRef.current + 1;
    reqSeqRef.current = seq;

    setLoadState('loading');
    setError(null);

    try {
      const [scanRes, eqRes, niftyRes] = await Promise.all([
        tradeRecommendationsApi.getScan(controller.signal),
        tradeRecommendationsApi.getEquityRecommendations({ limit: 25, signal: controller.signal }),
        tradeRecommendationsApi.getNiftyRecommendations('ALL', controller.signal),
      ]);

      if (reqSeqRef.current !== seq || controller.signal.aborted) {
        return;
      }

      setScanData(scanRes);
      setEquityData(eqRes);
      setNiftyData(niftyRes);
      setLoadState('success');
    } catch (err) {
      if (reqSeqRef.current !== seq || controller.signal.aborted) {
        return;
      }
      const msg = err instanceof Error ? err.message : 'Unable to load Vetoed Gatekeeper.';
      setError(msg);
      setLoadState('error');
    }
  }, []);

  useEffect(() => {
    void loadGatekeeper();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadGatekeeper]);

  return {
    scanData,
    equityData,
    niftyData,
    loadState,
    error,
    refresh: loadGatekeeper,
  };
}
