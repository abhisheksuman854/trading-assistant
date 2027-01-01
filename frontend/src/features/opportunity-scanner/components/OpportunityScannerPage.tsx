import { ErrorState, LoadingState, PageHeader, StatusIndicator } from '../../../components/shared';
import { Button, Card } from '../../../components/ui';
import { DataFreshnessIndicator } from '../../brokers/components';
import { useOpportunities } from '../hooks/useOpportunities';
import { OpportunityDetailPanel } from './OpportunityDetailPanel';
import { OpportunityScannerToolbar } from './OpportunityScannerToolbar';
import { OpportunitySummaryCards } from './OpportunitySummaryCards';
import { OpportunityTable } from './OpportunityTable';
import { OpportunityUnavailableState } from './OpportunityUnavailableState';

export function OpportunityScannerPage() {
  const {
    filters,
    workspaceMode,
    datasetProvenance,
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
    runHistoricalValidation,
    loadState,
    error,
    refresh,
  } = useOpportunities();

  const freshness = lifecycleData?.data_freshness ?? 'HISTORICAL_EOD';
  const sessionDate = lifecycleData?.session_date ?? null;
  const hasClientFilter =
    Boolean(filters.searchTerm.trim()) ||
    filters.decisionFilter !== 'ALL' ||
    filters.progressionFilter !== 'ALL' ||
    filters.freshnessFilter !== 'ALL';

  return (
    <Card className="space-y-4">
      <PageHeader
        title="NSE Opportunity Scanner"
        subtitle={`Dataset: ${datasetProvenance.datasetLabel} · Workspace preference: ${workspaceMode} · Source: ${lifecycleData?.data_source ?? 'PUBLIC_NSE_EOD'} (${lifecycleData?.archive_source ?? '--'}) · Session: ${sessionDate ?? '--'}`}
        badge={
          <div className="flex flex-wrap items-center gap-1.5">
            <DataFreshnessIndicator freshness={freshness} />
            <StatusIndicator
              label={datasetProvenance.badgeLabel}
              variant={datasetProvenance.badgeVariant}
            />
          </div>
        }
        actions={
          <Button
            variant="primary"
            size="sm"
            loading={loadState === 'loading'}
            onClick={() => void refresh()}
          >
            Refresh Scanner
          </Button>
        }
      />

      {loadState === 'loading' && !lifecycleData && (
        <LoadingState label="Loading NSE opportunity scanner..." rows={4} />
      )}

      {loadState === 'error' && error && (
        <ErrorState
          title="Unable to load opportunity scanner"
          message={error}
          onRetry={() => void refresh()}
        />
      )}

      {lifecycleData && lifecycleData.status === 'UNAVAILABLE' && (
        <OpportunityUnavailableState
          reason={lifecycleData.reason ?? 'Local EOD archive is currently unavailable.'}
          onRetry={() => void refresh()}
        />
      )}

      {lifecycleData && lifecycleData.status !== 'UNAVAILABLE' && (
        <>
          <OpportunitySummaryCards
            lifecycleData={lifecycleData}
            decisionCounts={decisionCounts}
            marketRegime={marketRegime}
            noActionableReason={noActionableReason}
          />

          {/* Historical Validation Context */}
          <Card subtle className="space-y-2" aria-label="Historical Validation Context">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-xs font-bold text-text-primary">
                  Historical Validation Context (Descriptive Research Only)
                </h3>
                <p className="text-[11px] text-text-secondary">
                  {(() => {
                    const wfProv = historicalValidation?.archive_provenance;
                    const eqRec = equityRecsData as unknown as {
                      universe_summary?: {
                        coverage?: { session_count?: number | null; latest_session?: string | null } | null;
                      } | null;
                    } | null;
                    const archCov = eqRec?.universe_summary?.coverage;
                    const wfText =
                      wfProv && typeof wfProv.session_count === 'number' && wfProv.latest_session
                        ? `Walk-forward evaluated ${wfProv.session_count} sessions through ${wfProv.latest_session}`
                        : null;
                    const archText =
                      archCov && typeof archCov.session_count === 'number' && archCov.latest_session
                        ? `Archive available: ${archCov.session_count} sessions through ${archCov.latest_session}`
                        : null;
                    if (wfText && archText) return `${wfText} (${archText}). `;
                    if (wfText) return `${wfText}. `;
                    if (archText) return `${archText} (walk-forward evaluation not yet run for this view). `;
                    return 'Validation metadata unavailable. ';
                  })()}
                  Past walk-forward results are descriptive only and not predictions of future profitability.
                </p>
              </div>
              {!includeWalkforward && (
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={runHistoricalValidation}
                >
                  Run Historical Validation
                </Button>
              )}
            </div>

            {historicalValidation && typeof historicalValidation.resolved_trades === 'number' && (
              <div className="flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11px] text-text-secondary">
                <span>Trades: {historicalValidation.resolved_trades}</span>
                <span>Win Rate: {historicalValidation.win_rate_pct ?? '--'}%</span>
                <span>Avg Net: {historicalValidation.avg_net_return_pct ?? '--'}%</span>
                <span>Profit Factor: {historicalValidation.profit_factor ?? '--'}</span>
                <span>Max Drawdown: {historicalValidation.max_drawdown_pct ?? '--'}%</span>
              </div>
            )}
          </Card>

          <OpportunityScannerToolbar
            searchTerm={filters.searchTerm}
            onSearchChange={filters.setSearchTerm}
            lifecycleFilter={filters.lifecycleFilter}
            onLifecycleChange={filters.setLifecycleFilter}
            decisionFilter={filters.decisionFilter}
            onDecisionChange={filters.setDecisionFilter}
            progressionFilter={filters.progressionFilter}
            onProgressionChange={filters.setProgressionFilter}
            freshnessFilter={filters.freshnessFilter}
            onFreshnessChange={filters.setFreshnessFilter}
            sortBy={filters.sortBy}
            onSortChange={filters.setSortBy}
            limit={filters.limit}
            onLimitChange={filters.setLimit}
            onReset={filters.resetFilters}
          />

          <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[11px] text-text-secondary">
            <span>
              Showing {rows.length} of {pagination.returned_count} loaded (Total matched:{' '}
              {pagination.matched_count})
              {hasClientFilter && ' · Search/decision/progression/freshness filters apply to the loaded page'}
            </span>
            <div className="flex items-center gap-2">
              <Button
                variant="secondary"
                size="sm"
                disabled={!pagination.has_prev || loadState === 'loading'}
                onClick={() => filters.setOffset(Math.max(0, pagination.offset - pagination.limit))}
              >
                Previous
              </Button>
              <span>
                Page {pagination.page} of {Math.max(1, pagination.total_pages)}
              </span>
              <Button
                variant="secondary"
                size="sm"
                disabled={!pagination.has_next || loadState === 'loading'}
                onClick={() => filters.setOffset(pagination.offset + pagination.limit)}
              >
                Next
              </Button>
            </div>
          </div>

          <OpportunityTable
            rows={rows}
            selectedSymbol={selectedSymbol}
            onSelectSymbol={(sym) =>
              setSelectedSymbol(selectedSymbol === sym ? null : sym)
            }
            onResetFilters={filters.resetFilters}
          />

          {selectedRow && (
            <OpportunityDetailPanel
              item={selectedRow}
              onClose={() => setSelectedSymbol(null)}
            />
          )}
        </>
      )}
    </Card>
  );
}
