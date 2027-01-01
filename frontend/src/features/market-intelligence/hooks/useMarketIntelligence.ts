import { useCallback, useEffect, useRef, useState } from 'react';
import { useAppStore } from '../../../stores/useAppStore';
import { useBrokerStore } from '../../brokers/stores/useBrokerStore';
import type {
  AsyncStatus,
  EquityRecommendationsResponse,
  MarketIntelligenceResponse,
  ScanResponse,
} from '../../../types';
import { marketIntelligenceApi } from '../api/marketIntelligenceApi';
import type { ArchiveSourceId } from '../types/marketIntelligence';
import { useWorkspaceMode } from './useWorkspaceMode';

export function useMarketIntelligence() {
  const statusPayload = useBrokerStore((s) => s.statusPayload);
  const fetchBrokersStatus = useBrokerStore((s) => s.fetchBrokersStatus);

  const [archiveSource, setArchiveSourceState] = useState<ArchiveSourceId>('candidate_34');
  const [selectedDate, setSelectedDateState] = useState<string>('');
  const [scanData, setScanData] = useState<ScanResponse | null>(null);
  const [intelligenceData, setIntelligenceData] = useState<MarketIntelligenceResponse | null>(null);
  const [recommendationsData, setRecommendationsData] = useState<EquityRecommendationsResponse | null>(null);
  const [recommendationsError, setRecommendationsError] = useState<string | null>(null);
  const [loadState, setLoadState] = useState<AsyncStatus>('idle');
  const [error, setError] = useState<string | null>(null);

  const reqSeqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  const routingStatus = statusPayload?.market_data_routing?.status ?? null;
  const { workspaceMode, setWorkspaceMode, resolution } = useWorkspaceMode({
    routingStatus,
    intelligenceData,
  });

  const loadAll = useCallback(
    async (opts?: { source?: ArchiveSourceId; date?: string }) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      const seq = reqSeqRef.current + 1;
      reqSeqRef.current = seq;
      const src = opts?.source ?? archiveSource;
      const dt = opts?.date ?? selectedDate;

      setLoadState('loading');
      setError(null);

      try {
        const [, scanRes, intelRes, recSettled] = await Promise.all([
          fetchBrokersStatus(controller.signal),
          marketIntelligenceApi.getScan(controller.signal),
          marketIntelligenceApi.getPublicEodIntelligence({
            source: src,
            date: dt || undefined,
            limit: 20,
            signal: controller.signal,
          }),
          marketIntelligenceApi
            .getEquityRecommendations({
              source: src,
              signal: controller.signal,
            })
            .then(
              (data) => ({ ok: true as const, data }),
              (recErr: unknown) => ({
                ok: false as const,
                error: recErr instanceof Error ? recErr.message : 'Unable to load equity recommendations.',
              }),
            ),
        ]);

        if (reqSeqRef.current !== seq || controller.signal.aborted) {
          return;
        }

        setScanData(scanRes);
        useAppStore.setState({ scan: scanRes, scanStatus: 'success', scanError: null });
        setIntelligenceData(intelRes);
        if (recSettled.ok) {
          setRecommendationsData(recSettled.data);
          setRecommendationsError(null);
        } else {
          setRecommendationsData(null);
          setRecommendationsError(recSettled.error);
        }
        if (!dt && intelRes.session_date) {
          setSelectedDateState(intelRes.session_date);
        }
        setLoadState('success');
      } catch (err) {
        if (reqSeqRef.current !== seq || controller.signal.aborted) {
          return;
        }
        const msg = err instanceof Error ? err.message : 'Unable to load market intelligence.';
        setError(msg);
        setLoadState('error');
      }
    },
    [archiveSource, selectedDate, fetchBrokersStatus],
  );

  useEffect(() => {
    void loadAll();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadAll]);

  const setArchiveSource = useCallback((nextSource: ArchiveSourceId) => {
    setArchiveSourceState(nextSource);
    setSelectedDateState('');
  }, []);

  const setSelectedDate = useCallback((nextDate: string) => {
    setSelectedDateState(nextDate);
  }, []);

  return {
    statusPayload,
    routingStatus,
    scanData,
    intelligenceData,
    recommendationsData,
    recommendationsError,
    loadState,
    error,
    archiveSource,
    selectedDate,
    setArchiveSource,
    setSelectedDate,
    workspaceMode,
    setWorkspaceMode,
    resolution,
    refresh: () => loadAll(),
  };
}
