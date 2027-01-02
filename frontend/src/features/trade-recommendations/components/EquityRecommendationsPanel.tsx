import { useMemo, useState } from 'react';
import { EmptyState, FilterBar, MetricCard, SearchInput } from '../../../components/shared';
import { Badge, Button, Card, Select } from '../../../components/ui';
import { DataFreshnessIndicator } from '../../brokers/components';
import { OpportunityProgressionIndicator, OpportunityScoreDisplay } from '../../opportunity-scanner/components';
import type { EquitySearchStatus } from '../hooks/useTradeRecommendations';
import type {
  EquityRecommendationDetail,
  EquityRecommendationsPayload,
} from '../types/recommendations';
import { BuyReadinessFunnelCard } from './BuyReadinessFunnelCard';
import { MarketScenarioCard } from './MarketScenarioCard';
import { RecommendationDecisionBadge } from './RecommendationDecisionBadge';
import { ShadowValidationSummaryCard } from './ShadowValidationSummaryCard';

export interface EquityRecommendationsPanelProps {
  readonly payload: EquityRecommendationsPayload | null;
  readonly selectedSymbol: string | null;
  readonly onSelectSymbol: (symbol: string | null) => void;
  readonly includeWalkforward: boolean;
  readonly onRunWalkforward: () => void;
  readonly searchTerm?: string;
  readonly onSearchTermChange?: (value: string) => void;
  readonly searchResults?: readonly EquityRecommendationDetail[];
  readonly searchStatus?: EquitySearchStatus;
  readonly searchMatchCount?: number;
  readonly searchLoading?: boolean;
  readonly searchError?: string | null;
}

type EquityDecisionFilter = 'ALL' | 'BUY' | 'WATCH' | 'NO_TRADE';

export function EquityRecommendationsPanel({
  payload,
  selectedSymbol,
  onSelectSymbol,
  includeWalkforward,
  onRunWalkforward,
  searchTerm: controlledSearchTerm,
  onSearchTermChange,
  searchResults,
  searchStatus = 'IDLE',
  searchMatchCount = 0,
  searchLoading = false,
  searchError = null,
}: EquityRecommendationsPanelProps) {
  const [decisionFilter, setDecisionFilter] = useState<EquityDecisionFilter>('ALL');
  const [localSearchTerm, setLocalSearchTerm] = useState('');

  const isUniverseSearchControlled = typeof onSearchTermChange === 'function';
  const searchTerm = isUniverseSearchControlled ? (controlledSearchTerm ?? '') : localSearchTerm;
  const handleSearchChange = (value: string) => {
    if (onSearchTermChange) {
      onSearchTermChange(value);
    } else {
      setLocalSearchTerm(value);
    }
  };

  const trimmedQuery = searchTerm.trim();
  const isSearchActive = Boolean(trimmedQuery);

  const allItems = useMemo(() => {
    if (!payload) return [] as readonly EquityRecommendationDetail[];
    return [
      ...(payload.buy_candidates ?? []),
      ...(payload.watch_candidates ?? []),
      ...(payload.rejected_samples ?? []),
    ];
  }, [payload]);

  const sourceItems = useMemo(() => {
    if (isUniverseSearchControlled && isSearchActive) {
      return searchResults ?? [];
    }
    return allItems;
  }, [isUniverseSearchControlled, isSearchActive, searchResults, allItems]);

  const filteredItems = useMemo(() => {
    const q = trimmedQuery.toUpperCase();
    return sourceItems.filter((item) => {
      if (!isUniverseSearchControlled && q && !item.symbol.toUpperCase().includes(q)) return false;
      if (decisionFilter !== 'ALL' && String(item.decision).toUpperCase() !== decisionFilter) {
        return false;
      }
      return true;
    });
  }, [sourceItems, isUniverseSearchControlled, trimmedQuery, decisionFilter]);

  if (!payload || payload.status === 'UNAVAILABLE') {
    return (
      <Card subtle>
        <EmptyState
          title="NSE Equity recommendations unavailable"
          description="Local NSE EOD research data is currently unavailable."
        />
      </Card>
    );
  }

  const dc = payload.decision_counts ?? {};
  const hv = payload.historical_validation;
  const wfProv = hv?.archive_provenance;
  const archCov = payload.universe_summary?.coverage;
  const wfText =
    wfProv && typeof wfProv.session_count === 'number' && wfProv.latest_session
      ? `Walk-forward evaluated ${wfProv.session_count} sessions through ${wfProv.latest_session}`
      : null;
  const archText =
    archCov && typeof archCov.session_count === 'number' && archCov.latest_session
      ? `Archive available: ${archCov.session_count} sessions through ${archCov.latest_session}`
      : null;
  const validationMetaText =
    wfText && archText
      ? `${wfText} (${archText}).`
      : wfText
        ? `${wfText}.`
        : archText
          ? `${archText} (walk-forward evaluation not yet run for this view).`
          : 'Validation metadata unavailable.';

  return (
    <div className="space-y-3" aria-label="NSE Equity Recommendations">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="space-y-0.5">
          <h3 className="text-sm font-bold text-text-primary">NSE Equity Recommendations (Historical EOD)</h3>
          <p className="font-mono text-[11px] text-text-secondary">
            Source: {payload.data_source ?? 'PUBLIC_NSE_EOD'} ({payload.archive_source ?? '--'}) · Session:{' '}
            {payload.session_date ?? '--'} · Regime: {payload.market_regime ?? '--'}
          </p>
        </div>
        <DataFreshnessIndicator freshness={payload.data_freshness ?? 'HISTORICAL_EOD'} />
      </div>

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
        <MetricCard label="BUY Candidates" value={dc.BUY ?? 0} detail="Met all configured entry gates" />
        <MetricCard label="WATCH Candidates" value={dc.WATCH ?? 0} detail="Monitoring; conditions pending" />
        <MetricCard label="NO_TRADE (Rejected)" value={dc.NO_TRADE ?? 0} detail="Did not meet rules" />
      </div>

      {payload.market_scenario && (
        <MarketScenarioCard
          scenario={payload.market_scenario}
          horizonCapabilities={payload.horizon_capabilities}
        />
      )}

      {payload.market_context && (
        <Card subtle className="space-y-1.5" aria-label="Broad-Market Context">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs font-bold text-text-primary">Broad-Market Context</p>
            <Badge variant={payload.market_context.breadth_regime === 'WEAK_RISK_OFF_BREADTH' ? 'warning' : 'neutral'}>
              {payload.market_context.breadth_regime ?? 'UNAVAILABLE'}
            </Badge>
          </div>
          {payload.market_context.summary && (
            <p className="text-xs text-text-secondary">{payload.market_context.summary}</p>
          )}
          <div className="flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11px] text-text-secondary">
            <span>Regime: {payload.market_context.market_regime ?? 'UNAVAILABLE'}</span>
            <span>
              Above 20-DMA:{' '}
              {typeof payload.market_context.pct_above_20_sma === 'number'
                ? `${payload.market_context.pct_above_20_sma.toFixed(2)}%`
                : 'UNAVAILABLE'}
            </span>
            <span>
              A/D Ratio:{' '}
              {typeof payload.market_context.advance_decline_ratio === 'number'
                ? payload.market_context.advance_decline_ratio.toFixed(2)
                : 'UNAVAILABLE'}
            </span>
            <span>Status: {payload.market_context.data_status ?? 'UNAVAILABLE'}</span>
            <span>Provenance: {payload.market_context.provenance ?? 'UNAVAILABLE'}</span>
            <span>Session: {payload.market_context.session_date ?? 'UNAVAILABLE'}</span>
          </div>
          <p className="text-[11px] text-text-muted">
            Market context provides background participation only and does not independently confirm a trade.
          </p>
        </Card>
      )}

      {payload.no_actionable_reason && (
        <div className="rounded-lg border border-info/30 bg-info/5 px-3 py-2 text-xs text-text-primary" role="status">
          <b>Why 0 BUY recommendations:</b> {payload.no_actionable_reason}
        </div>
      )}

      {payload.buy_readiness_funnel && (
        <BuyReadinessFunnelCard funnel={payload.buy_readiness_funnel} />
      )}

      <Card subtle className="space-y-1.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-[11px] text-text-secondary">
            <b>Historical Validation Limitation:</b> {validationMetaText} Past walk-forward expectancy is descriptive only and not proof of profitability.
          </p>
          {!includeWalkforward && (
            <Button variant="secondary" size="sm" onClick={onRunWalkforward}>
              Run Historical Validation
            </Button>
          )}
        </div>
        {hv && typeof hv.resolved_trades === 'number' && (
          <div className="flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11px] text-text-secondary">
            <span>Trades: {hv.resolved_trades}</span>
            <span>Win Rate: {hv.overall_descriptive?.win_rate_pct ?? '--'}%</span>
            <span>Avg Net: {hv.overall_descriptive?.avg_net_return_pct ?? '--'}%</span>
            <span>Profit Factor: {hv.overall_descriptive?.profit_factor ?? '--'}</span>
            <span>Max Drawdown: {hv.overall_descriptive?.max_drawdown_pct ?? '--'}%</span>
          </div>
        )}
      </Card>

      {hv && (hv.decision_cohorts || hv.portfolio_simulation) && (
        <ShadowValidationSummaryCard validation={hv} archiveSource={payload.archive_source} />
      )}

      <FilterBar>
        <SearchInput
          aria-label="Filter equity recommendations"
          placeholder="Search symbol..."
          value={searchTerm}
          onChange={(ev) => handleSearchChange(ev.target.value)}
          className="w-44 font-mono"
        />
        <Select
          aria-label="Filter by recommendation decision"
          value={decisionFilter}
          onChange={(ev) => setDecisionFilter(ev.target.value as EquityDecisionFilter)}
          className="w-44 font-mono"
        >
          <option value="ALL">All Decisions ({allItems.length})</option>
          <option value="BUY">BUY ({dc.BUY ?? 0})</option>
          <option value="WATCH">WATCH ({dc.WATCH ?? 0})</option>
          <option value="NO_TRADE">NO_TRADE ({dc.NO_TRADE ?? 0})</option>
        </Select>
      </FilterBar>

      {isUniverseSearchControlled && isSearchActive && (
        <div
          className="rounded-lg border border-border bg-surface-subtle px-3 py-2 text-xs text-text-secondary"
          role="status"
          aria-live="polite"
        >
          {searchLoading ? (
            <span>Searching full evaluated NSE universe for &ldquo;{trimmedQuery.toUpperCase()}&rdquo;&hellip;</span>
          ) : searchStatus === 'SEARCH_ERROR' ? (
            <span className="text-danger">
              <b>SEARCH_ERROR:</b> {searchError ?? 'Unable to query evaluated NSE universe.'}
            </span>
          ) : searchStatus === 'FOUND' ? (
            <span>
              <b>FOUND:</b> Showing {searchMatchCount} match{searchMatchCount === 1 ? '' : 'es'} across the full evaluated NSE universe for &ldquo;{trimmedQuery.toUpperCase()}&rdquo;.
            </span>
          ) : searchStatus === 'DATA_UNAVAILABLE' ? (
            <span className="text-warning">
              <b>DATA_UNAVAILABLE:</b> &ldquo;{trimmedQuery.toUpperCase()}&rdquo; is in the evaluated universe, but required market data prevents full evaluation.
            </span>
          ) : searchStatus === 'NOT_IN_EVALUATED_UNIVERSE' ? (
            <span>
              <b>NOT_IN_EVALUATED_UNIVERSE:</b> &ldquo;{trimmedQuery.toUpperCase()}&rdquo; was not found in the currently evaluated NSE universe.
            </span>
          ) : null}
        </div>
      )}

      {filteredItems.length === 0 ? (
        isUniverseSearchControlled && isSearchActive && searchLoading ? (
          <EmptyState
            title="Searching evaluated NSE universe..."
            description={`Checking all evaluated equities for "${trimmedQuery.toUpperCase()}".`}
          />
        ) : isUniverseSearchControlled && isSearchActive && searchStatus === 'SEARCH_ERROR' ? (
          <EmptyState
            title="Search failed"
            description={searchError ?? 'Unable to search the evaluated NSE universe right now.'}
          />
        ) : isUniverseSearchControlled && isSearchActive && searchStatus === 'NOT_IN_EVALUATED_UNIVERSE' ? (
          <EmptyState
            title="Symbol not in evaluated universe"
            description={`"${trimmedQuery.toUpperCase()}" is not part of the currently evaluated NSE recommendation universe.`}
          />
        ) : isUniverseSearchControlled && isSearchActive && searchStatus === 'DATA_UNAVAILABLE' ? (
          <EmptyState
            title="Data unavailable for this symbol"
            description={`"${trimmedQuery.toUpperCase()}" is recognized, but required historical data is unavailable or insufficient.`}
          />
        ) : isUniverseSearchControlled && isSearchActive && sourceItems.length > 0 && decisionFilter !== 'ALL' ? (
          <EmptyState
            title="Matches hidden by decision filter"
            description={`Found ${sourceItems.length} match(es) for "${trimmedQuery.toUpperCase()}" in the full universe, but none match ${decisionFilter}. Switch back to All Decisions to view them.`}
          />
        ) : (
          <EmptyState
            title="No equity recommendations match current filter"
            description="Try switching decision filter or clearing the search term."
          />
        )
      ) : (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-3">
          {filteredItems.map((item) => {
            const isSelected = item.symbol === selectedSymbol;
            const px = item.last_eod_close ?? item.price_provenance?.price;
            const prog = String(
              item.setup_progression?.progression_state ??
                item.setup_progression?.state ??
                'INSUFFICIENT_EVIDENCE',
            );
            const lc = String(item.opportunity_ranking?.lifecycle_state ?? 'DEVELOPING');
            return (
              <Card
                key={item.symbol}
                subtle
                className={`flex flex-col justify-between space-y-2.5 ${isSelected ? 'border-brand' : ''}`}
              >
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      <span className="font-mono text-sm font-bold text-text-primary">{item.symbol}</span>
                      <Badge variant="neutral">{item.exchange ?? 'NSE'}</Badge>
                    </div>
                    <RecommendationDecisionBadge decision={item.decision} />
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-xs text-text-secondary">
                    <span>{typeof px === 'number' ? `₹${px.toFixed(2)}` : 'Unavailable'}</span>
                    <DataFreshnessIndicator freshness={item.data_freshness ?? 'HISTORICAL_EOD'} />
                  </div>

                  <OpportunityScoreDisplay
                    score={item.opportunity_ranking?.ranking_score ?? item.ranking?.composite_rank_score}
                    rank={item.opportunity_ranking?.rank}
                    priorityGroup={item.opportunity_ranking?.priority_group}
                  />

                  <OpportunityProgressionIndicator
                    lifecycleState={lc}
                    progressionState={prog}
                  />

                  {item.explanation && (
                    <p className="line-clamp-3 text-xs text-text-secondary">{item.explanation}</p>
                  )}
                </div>

                <Button
                  variant={isSelected ? 'primary' : 'secondary'}
                  size="sm"
                  aria-expanded={isSelected}
                  onClick={() => onSelectSymbol(isSelected ? null : item.symbol)}
                >
                  {isSelected ? 'Viewing Details ↓ (Click to Hide)' : 'Inspect Details'}
                </Button>
              </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}
