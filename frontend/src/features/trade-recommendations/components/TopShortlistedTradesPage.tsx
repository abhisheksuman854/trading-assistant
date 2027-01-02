import { useEffect, useMemo, useRef, useState } from 'react';
import { ErrorState, LoadingState, PageHeader, StatusIndicator } from '../../../components/shared';
import { Button, Card } from '../../../components/ui';
import { useTradeRecommendations } from '../hooks/useTradeRecommendations';
import { EquityRecommendationsPanel } from './EquityRecommendationsPanel';
import { NiftyRecommendationPanel } from './NiftyRecommendationPanel';
import { RecommendationDetailPanel } from './RecommendationDetailPanel';

export function TopShortlistedTradesPage() {
  const {
    routingStatus,
    niftyData,
    equityData,
    includeWalkforward,
    runHistoricalValidation,
    loadState,
    error,
    refresh,
    searchTerm,
    setSearchTerm,
    searchResults,
    searchStatus,
    searchMatchCount,
    searchLoading,
    searchError,
  } = useTradeRecommendations();

  const [selectedSymbol, setSelectedSymbol] = useState<string | null>(null);
  const detailPanelRef = useRef<HTMLDivElement | null>(null);

  const selectedItem = useMemo(() => {
    if (!selectedSymbol || !equityData) return null;
    const pool = [
      ...searchResults,
      ...(equityData.buy_candidates ?? []),
      ...(equityData.watch_candidates ?? []),
      ...(equityData.rejected_samples ?? []),
    ];
    return pool.find((item) => item.symbol === selectedSymbol) ?? null;
  }, [selectedSymbol, equityData, searchResults]);

  useEffect(() => {
    if (selectedSymbol && detailPanelRef.current?.scrollIntoView) {
      detailPanelRef.current.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }, [selectedSymbol]);

  return (
    <Card className="space-y-5">
      <PageHeader
        title="Top Shortlisted Trades"
        subtitle="Unified NIFTY Intraday, NIFTY Swing, and NSE Equity decision view. Strictly read-only; never fabricates targets, stops, or probabilities."
        badge={
          <StatusIndicator
            label={
              equityData?.order_execution_enabled === false
                ? 'Order Execution: DISABLED (Read-Only)'
                : 'Read-Only'
            }
            variant="neutral"
          />
        }
        actions={
          <Button
            variant="primary"
            size="sm"
            loading={loadState === 'loading'}
            onClick={() => void refresh()}
          >
            Refresh Recommendations
          </Button>
        }
      />

      {loadState === 'loading' && !niftyData && !equityData && (
        <LoadingState label="Loading NIFTY and NSE Equity recommendations..." rows={4} />
      )}

      {loadState === 'error' && error && (
        <ErrorState
          title="Unable to load trade recommendations"
          message={error}
          onRetry={() => void refresh()}
        />
      )}

      {(niftyData || equityData) && (
        <div className="space-y-6">
          <NiftyRecommendationPanel payload={niftyData} routingStatus={routingStatus} />

          <EquityRecommendationsPanel
            payload={equityData}
            selectedSymbol={selectedSymbol}
            onSelectSymbol={setSelectedSymbol}
            includeWalkforward={includeWalkforward}
            onRunWalkforward={runHistoricalValidation}
            searchTerm={searchTerm}
            onSearchTermChange={setSearchTerm}
            searchResults={searchResults}
            searchStatus={searchStatus}
            searchMatchCount={searchMatchCount}
            searchLoading={searchLoading}
            searchError={searchError}
          />

          {selectedItem && (
            <div ref={detailPanelRef} className="scroll-mt-32">
              <RecommendationDetailPanel
                item={selectedItem}
                marketContext={equityData?.market_context}
                onClose={() => setSelectedSymbol(null)}
              />
            </div>
          )}
        </div>
      )}
    </Card>
  );
}
