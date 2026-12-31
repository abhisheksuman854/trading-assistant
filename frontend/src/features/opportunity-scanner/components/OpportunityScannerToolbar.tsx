import { FilterBar, SearchInput } from '../../../components/shared';
import { Button, Select } from '../../../components/ui';
import type {
  DecisionFilter,
  FreshnessFilter,
  LifecycleFilter,
  ProgressionFilter,
  ScannerSortBy,
} from '../hooks/useOpportunityFilters';

export interface OpportunityScannerToolbarProps {
  readonly searchTerm: string;
  readonly onSearchChange: (val: string) => void;
  readonly lifecycleFilter: LifecycleFilter;
  readonly onLifecycleChange: (val: LifecycleFilter) => void;
  readonly decisionFilter: DecisionFilter;
  readonly onDecisionChange: (val: DecisionFilter) => void;
  readonly progressionFilter: ProgressionFilter;
  readonly onProgressionChange: (val: ProgressionFilter) => void;
  readonly freshnessFilter: FreshnessFilter;
  readonly onFreshnessChange: (val: FreshnessFilter) => void;
  readonly sortBy: ScannerSortBy;
  readonly onSortChange: (val: ScannerSortBy) => void;
  readonly limit: number;
  readonly onLimitChange: (val: number) => void;
  readonly onReset: () => void;
}

export function OpportunityScannerToolbar({
  searchTerm,
  onSearchChange,
  lifecycleFilter,
  onLifecycleChange,
  decisionFilter,
  onDecisionChange,
  progressionFilter,
  onProgressionChange,
  freshnessFilter,
  onFreshnessChange,
  sortBy,
  onSortChange,
  limit,
  onLimitChange,
  onReset,
}: OpportunityScannerToolbarProps) {
  return (
    <FilterBar className="rounded-lg border border-border bg-surface-subtle p-2.5">
      <SearchInput
        aria-label="Search symbol"
        placeholder="Search symbol..."
        value={searchTerm}
        onChange={(ev) => onSearchChange(ev.target.value)}
        className="w-40 font-mono"
      />

      <Select
        aria-label="Filter by lifecycle state"
        value={lifecycleFilter}
        onChange={(ev) => onLifecycleChange(ev.target.value as LifecycleFilter)}
        className="w-44 font-mono"
      >
        <option value="ALL">Lifecycle: All</option>
        <option value="DEVELOPING">Developing</option>
        <option value="CONFIRMED">Confirmed</option>
        <option value="WEAKENING">Weakening</option>
        <option value="INVALIDATED">Invalidated</option>
        <option value="INSUFFICIENT_DATA">Insufficient Data</option>
        <option value="UNAVAILABLE">Unavailable</option>
      </Select>

      <Select
        aria-label="Filter by decision"
        value={decisionFilter}
        onChange={(ev) => onDecisionChange(ev.target.value as DecisionFilter)}
        className="w-40 font-mono"
      >
        <option value="ALL">Decision: All</option>
        <option value="BUY">BUY</option>
        <option value="WATCH">WATCH</option>
        <option value="NO_TRADE">NO_TRADE</option>
        <option value="INSUFFICIENT_DATA">Insufficient Data</option>
        <option value="UNAVAILABLE">Unavailable</option>
      </Select>

      <Select
        aria-label="Filter by setup progression"
        value={progressionFilter}
        onChange={(ev) => onProgressionChange(ev.target.value as ProgressionFilter)}
        className="w-44 font-mono"
      >
        <option value="ALL">Progression: All</option>
        <option value="IMPROVING">Improving</option>
        <option value="UNCHANGED">Unchanged</option>
        <option value="DETERIORATING">Deteriorating</option>
        <option value="INVALIDATED">Invalidated</option>
        <option value="INSUFFICIENT_EVIDENCE">Insufficient Evidence</option>
      </Select>

      <Select
        aria-label="Filter by freshness"
        value={freshnessFilter}
        onChange={(ev) => onFreshnessChange(ev.target.value as FreshnessFilter)}
        className="w-40 font-mono"
      >
        <option value="ALL">Freshness: All</option>
        <option value="HISTORICAL_EOD">Historical EOD</option>
        <option value="LIVE">Live</option>
        <option value="STALE">Stale</option>
        <option value="UNAVAILABLE">Unavailable</option>
      </Select>

      <Select
        aria-label="Sort opportunities"
        value={sortBy}
        onChange={(ev) => onSortChange(ev.target.value as ScannerSortBy)}
        className="w-40 font-mono"
      >
        <option value="RANK_DESC">Sort: Score (High-Low)</option>
        <option value="SYMBOL_ASC">Sort: Symbol (A-Z)</option>
        <option value="DECISION">Sort: Decision</option>
      </Select>

      <Select
        aria-label="Page size"
        value={String(limit)}
        onChange={(ev) => onLimitChange(Number(ev.target.value))}
        className="w-28 font-mono"
      >
        <option value="10">10 / page</option>
        <option value="25">25 / page</option>
        <option value="50">50 / page</option>
      </Select>

      <Button variant="ghost" size="sm" onClick={onReset}>
        Reset Filters
      </Button>
    </FilterBar>
  );
}
