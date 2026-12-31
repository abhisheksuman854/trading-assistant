import { useCallback, useState } from 'react';
import type { LifecycleState } from '../../../types';

export type DecisionFilter =
  | 'ALL'
  | 'BUY'
  | 'WATCH'
  | 'NO_TRADE'
  | 'INSUFFICIENT_DATA'
  | 'UNAVAILABLE';

export type LifecycleFilter = 'ALL' | LifecycleState;

export type ProgressionFilter =
  | 'ALL'
  | 'IMPROVING'
  | 'UNCHANGED'
  | 'DETERIORATING'
  | 'INVALIDATED'
  | 'INSUFFICIENT_EVIDENCE';

export type FreshnessFilter = 'ALL' | 'LIVE' | 'HISTORICAL_EOD' | 'STALE' | 'UNAVAILABLE';

export type ScannerSortBy = 'RANK_DESC' | 'SYMBOL_ASC' | 'DECISION';

export function useOpportunityFilters() {
  const [searchTerm, setSearchTerm] = useState('');
  const [lifecycleFilter, setLifecycleFilterState] = useState<LifecycleFilter>('ALL');
  const [decisionFilter, setDecisionFilter] = useState<DecisionFilter>('ALL');
  const [progressionFilter, setProgressionFilter] = useState<ProgressionFilter>('ALL');
  const [freshnessFilter, setFreshnessFilter] = useState<FreshnessFilter>('ALL');
  const [sortBy, setSortBy] = useState<ScannerSortBy>('RANK_DESC');
  const [limit, setLimitState] = useState(25);
  const [offset, setOffset] = useState(0);

  const setLifecycleFilter = useCallback((next: LifecycleFilter) => {
    setLifecycleFilterState(next);
    setOffset(0);
  }, []);

  const setLimit = useCallback((nextLimit: number) => {
    setLimitState(nextLimit);
    setOffset(0);
  }, []);

  const resetFilters = useCallback(() => {
    setSearchTerm('');
    setLifecycleFilterState('ALL');
    setDecisionFilter('ALL');
    setProgressionFilter('ALL');
    setFreshnessFilter('ALL');
    setSortBy('RANK_DESC');
    setOffset(0);
  }, []);

  return {
    searchTerm,
    setSearchTerm,
    lifecycleFilter,
    setLifecycleFilter,
    decisionFilter,
    setDecisionFilter,
    progressionFilter,
    setProgressionFilter,
    freshnessFilter,
    setFreshnessFilter,
    sortBy,
    setSortBy,
    limit,
    setLimit,
    offset,
    setOffset,
    resetFilters,
  };
}
