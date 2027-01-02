import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useBrokerStore } from '../../brokers/stores/useBrokerStore';
import { useWorkspaceMode } from '../../market-intelligence/hooks/useWorkspaceMode';
import type {
  AsyncStatus,
  EquityRecommendationsResponse,
  OpportunityLifecycleResponse,
} from '../../../types';
import { opportunityScannerApi } from '../api/opportunityScannerApi';
import type {
  HistoricalValidationMetrics,
  OpportunityAssessmentRow,
  ScannerPaginationInfo,
} from '../types/opportunity';
import { useOpportunityFilters } from './useOpportunityFilters';

export function extractDecision(row: OpportunityAssessmentRow): string {
  const explicit = row.decision ?? row.decision_timing?.swing?.decision;
  if (explicit) return String(explicit).toUpperCase();
  const lc = String(row.lifecycle_state || 'UNAVAILABLE').toUpperCase();
  if (lc === 'CONFIRMED') return 'WATCH';
  if (lc === 'DEVELOPING') return 'WATCH';
  if (lc === 'WEAKENING' || lc === 'INVALIDATED') return 'NO_TRADE';
  if (lc === 'INSUFFICIENT_DATA') return 'INSUFFICIENT_DATA';
  return 'UNAVAILABLE';
}

export function extractProgressionState(row: OpportunityAssessmentRow): string {
  if (!row.setup_progression) return 'INSUFFICIENT_EVIDENCE';
  if (typeof row.setup_progression === 'string') return row.setup_progression.toUpperCase();
  return String(
    row.setup_progression.progression_state ??
      row.setup_progression.state ??
      row.setup_progression.direction ??
      'INSUFFICIENT_EVIDENCE',
  ).toUpperCase();
}

export interface ExtractedRanking {
  readonly score: number | null;
  readonly rank: number | null;
  readonly priorityGroup: string | null;
  readonly components: Record<string, number | null> | undefined;
  readonly explanation: string | null;
}

export function extractRanking(row: OpportunityAssessmentRow): ExtractedRanking {
  const r = row.opportunity_ranking;
  const rawScore = r?.ranking_score ?? row.priority_score;
  const rawRank = r?.rank ?? row.rank;
  let components: Record<string, number | null> | undefined;
  if (r?.factor_breakdown) {
    components = {};
    for (const [k, v] of Object.entries(r.factor_breakdown)) {
      if (v === null || typeof v === 'number') {
        components[k] = v;
      }
    }
  } else {
    components = row.score_components;
  }
  return {
    score: typeof rawScore === 'number' && Number.isFinite(rawScore) ? rawScore : null,
    rank: typeof rawRank === 'number' && Number.isFinite(rawRank) ? rawRank : null,
    priorityGroup: r?.priority_group ?? row.priority_group ?? null,
    components,
    explanation: r?.ranking_explanation ?? null,
  };
}

export interface DatasetProvenanceInfo {
  readonly isLiveDataset: boolean;
  readonly badgeLabel: string;
  readonly badgeVariant: 'success' | 'info' | 'warning' | 'neutral';
  readonly datasetLabel: string;
}

export function resolveDatasetProvenance(
  lifecycleData: Pick<
    OpportunityLifecycleResponse,
    'status' | 'data_source' | 'data_freshness' | 'session_date'
  > | null,
  liveReady: boolean,
): DatasetProvenanceInfo {
  if (!lifecycleData || lifecycleData.status === 'UNAVAILABLE') {
    return {
      isLiveDataset: false,
      badgeLabel: 'DATASET UNAVAILABLE',
      badgeVariant: 'warning',
      datasetLabel: 'Unavailable',
    };
  }
  const src = String(lifecycleData.data_source || '').toUpperCase();
  const fresh = String(lifecycleData.data_freshness || '').toUpperCase();
  const isHistorical =
    src === 'PUBLIC_NSE_EOD' || fresh === 'HISTORICAL_EOD' || !src;

  if (!isHistorical && liveReady && (fresh === 'LIVE' || fresh === 'FRESH')) {
    return {
      isLiveDataset: true,
      badgeLabel: 'LIVE DATASET',
      badgeVariant: 'success',
      datasetLabel: 'Live Market',
    };
  }

  if (fresh === 'UNAVAILABLE' && !lifecycleData.session_date) {
    return {
      isLiveDataset: false,
      badgeLabel: 'PROVENANCE UNAVAILABLE',
      badgeVariant: 'neutral',
      datasetLabel: 'Unavailable',
    };
  }

  return {
    isLiveDataset: false,
    badgeLabel: 'HISTORICAL EOD DATASET',
    badgeVariant: 'info',
    datasetLabel: 'Historical EOD',
  };
}

export function useOpportunities() {
  const filters = useOpportunityFilters();
  const statusPayload = useBrokerStore((s) => s.statusPayload);
  const routingStatus = statusPayload?.market_data_routing?.status ?? null;
  const { workspaceMode, resolution } = useWorkspaceMode({
    routingStatus,
    intelligenceData: null,
  });

  const [lifecycleData, setLifecycleData] = useState<OpportunityLifecycleResponse | null>(null);
  const [equityRecsData, setEquityRecsData] = useState<EquityRecommendationsResponse | null>(null);
  const [includeWalkforward, setIncludeWalkforward] = useState(false);
  const [loadState, setLoadState] = useState<AsyncStatus>('idle');
  const [error, setError] = useState<string | null>(null);
  const [selectedSymbol, setSelectedSymbol] = useState<string | null>(null);

  const reqSeqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  const loadScanner = useCallback(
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
        const [lcRes, eqRes] = await Promise.all([
          opportunityScannerApi.getLifecycleOpportunities({
            state: filters.lifecycleFilter,
            limit: filters.limit,
            offset: filters.offset,
            signal: controller.signal,
          }),
          opportunityScannerApi.getEquityRecommendations({
            limit: 12,
            includeWalkforward: wf,
            signal: controller.signal,
          }),
        ]);

        if (reqSeqRef.current !== seq || controller.signal.aborted) {
          return;
        }

        setLifecycleData(lcRes);
        setEquityRecsData(eqRes);
        setLoadState('success');
      } catch (err) {
        if (reqSeqRef.current !== seq || controller.signal.aborted) {
          return;
        }
        const msg = err instanceof Error ? err.message : 'Unable to load opportunity scanner.';
        setError(msg);
        setLoadState('error');
      }
    },
    [filters.lifecycleFilter, filters.limit, filters.offset, includeWalkforward],
  );

  useEffect(() => {
    void loadScanner();
    return () => {
      abortRef.current?.abort();
    };
  }, [loadScanner]);

  const rows = useMemo(() => {
    const raw = (lifecycleData?.assessments ?? []) as readonly OpportunityAssessmentRow[];
    const q = filters.searchTerm.trim().toUpperCase();

    const filtered = raw.filter((row) => {
      if (q && !row.symbol.toUpperCase().includes(q)) return false;
      if (filters.decisionFilter !== 'ALL' && extractDecision(row) !== filters.decisionFilter) {
        return false;
      }
      if (
        filters.progressionFilter !== 'ALL' &&
        extractProgressionState(row) !== filters.progressionFilter
      ) {
        return false;
      }
      if (
        filters.freshnessFilter !== 'ALL' &&
        String(row.data_freshness ?? 'UNAVAILABLE').toUpperCase() !== filters.freshnessFilter
      ) {
        return false;
      }
      return true;
    });

    const sorted = [...filtered];
    if (filters.sortBy === 'SYMBOL_ASC') {
      sorted.sort((a, b) => a.symbol.localeCompare(b.symbol));
    } else if (filters.sortBy === 'DECISION') {
      sorted.sort((a, b) => extractDecision(a).localeCompare(extractDecision(b)));
    } else {
      sorted.sort((a, b) => {
        const sa = extractRanking(a).score ?? -1;
        const sb = extractRanking(b).score ?? -1;
        return sb - sa;
      });
    }
    return sorted;
  }, [
    lifecycleData,
    filters.searchTerm,
    filters.decisionFilter,
    filters.progressionFilter,
    filters.freshnessFilter,
    filters.sortBy,
  ]);

  const selectedRow = useMemo(
    () => rows.find((r) => r.symbol === selectedSymbol) ?? null,
    [rows, selectedSymbol],
  );

  const pagination: ScannerPaginationInfo = useMemo(() => {
    const matched = lifecycleData?.matched_count ?? 0;
    const returned = lifecycleData?.returned_count ?? rows.length;
    const lim = lifecycleData?.limit ?? filters.limit;
    const off = lifecycleData?.offset ?? filters.offset;
    const totalPages = matched > 0 ? Math.ceil(matched / lim) : 0;
    const page = lim > 0 ? Math.floor(off / lim) + 1 : 1;
    return {
      limit: lim,
      offset: off,
      matched_count: matched,
      returned_count: returned,
      has_prev: off > 0,
      has_next: off + returned < matched,
      page,
      total_pages: totalPages,
    };
  }, [lifecycleData, rows.length, filters.limit, filters.offset]);

  const eqRecord = equityRecsData as unknown as Record<string, unknown> | null;
  const decisionCounts = (eqRecord?.decision_counts ?? equityRecsData?.counts ?? null) as Record<
    string,
    number
  > | null;
  const historicalValidation = (eqRecord?.historical_validation ??
    equityRecsData?.walkforward ??
    null) as HistoricalValidationMetrics | null;
  const noActionableReason =
    typeof eqRecord?.no_actionable_reason === 'string' ? eqRecord.no_actionable_reason : null;
  const marketRegime =
    typeof eqRecord?.market_regime === 'string' ? eqRecord.market_regime : null;

  const datasetProvenance = useMemo(
    () => resolveDatasetProvenance(lifecycleData, resolution.liveReady),
    [lifecycleData, resolution.liveReady],
  );

  return {
    filters,
    workspaceMode,
    resolution,
    datasetProvenance,
    routingStatus,
    lifecycleData,
    equityRecsData,
    rows,
    selectedRow,
    selectedSymbol,
    setSelectedSymbol,
    pagination,
    decisionCounts,
    historicalValidation,
    noActionableReason,
    marketRegime,
    includeWalkforward,
    runHistoricalValidation: () => setIncludeWalkforward(true),
    loadState,
    error,
    refresh: () => loadScanner(),
  };
}
