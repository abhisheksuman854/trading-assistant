import { ErrorState, LoadingState, PageHeader, StatusIndicator } from '../../../components/shared';
import { Button, Card } from '../../../components/ui';
import { useMarketIntelligence } from '../hooks/useMarketIntelligence';
import { AdvanceDeclineRing } from './AdvanceDeclineRing';
import { IndexDetailsOhlcPanel } from './IndexDetailsOhlcPanel';
import { MarketBreadthPanel } from './MarketBreadthPanel';
import { MarketDataProvenance } from './MarketDataProvenance';
import { MarketHeatmapPanel } from './MarketHeatmapPanel';
import { MarketPulseSummary } from './MarketPulseSummary';
import { MarketScenarioSummaryStrip } from './MarketScenarioSummaryStrip';
import { MarketSessionStatus } from './MarketSessionStatus';
import { MarketUnavailableState } from './MarketUnavailableState';
import { SectorIndicesPanel } from './SectorIndicesPanel';
import { TopMoversPanel } from './TopMoversPanel';
import { TopWatchCandidates } from './TopWatchCandidates';
import { WorkspaceModeSwitcher } from './WorkspaceModeSwitcher';

export function MarketIntelligencePage() {
  const {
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
    refresh,
  } = useMarketIntelligence();

  const exchangeDate =
    resolution.activeSource === 'LIVE_MARKET'
      ? (routingStatus?.exchange_session_date ?? intelligenceData?.session_date)
      : (intelligenceData?.session_date ?? routingStatus?.exchange_session_date);

  return (
    <Card className="space-y-3">
      <PageHeader
        title="Market Intelligence"
        subtitle="Major Indian indices, market regime, breadth, and verified EOD vs snapshot provenance."
        badge={
          <StatusIndicator
            label={
              resolution.activeSource === 'LIVE_MARKET'
                ? 'Live data is ready'
                : resolution.activeSource === 'HISTORICAL_EOD'
                  ? 'Using historical market data'
                  : 'Data unavailable'
            }
            variant={
              resolution.activeSource === 'LIVE_MARKET'
                ? 'success'
                : resolution.activeSource === 'HISTORICAL_EOD'
                  ? 'info'
                  : 'warning'
            }
          />
        }
        actions={
          <Button
            variant="primary"
            size="sm"
            loading={loadState === 'loading'}
            onClick={() => void refresh()}
          >
            Refresh
          </Button>
        }
      />

      <MarketSessionStatus
        marketSession={routingStatus?.market_session}
        exchangeSessionDate={exchangeDate}
      />

      {loadState !== 'error' && (
        <MarketScenarioSummaryStrip
          data={recommendationsData}
          error={recommendationsError}
          loading={loadState === 'loading'}
        />
      )}

      {loadState === 'loading' && !intelligenceData && !scanData && (
        <LoadingState label="Loading market intelligence..." rows={4} />
      )}

      {loadState === 'error' && error && (
        <ErrorState
          title="Unable to load market intelligence"
          message={error}
          onRetry={() => void refresh()}
        />
      )}

      {loadState !== 'error' && resolution.activeSource === 'UNAVAILABLE' && (loadState === 'success' || intelligenceData || routingStatus) && (
        <MarketUnavailableState
          resolution={resolution}
          onRetry={() => void refresh()}
          onSwitchMode={setWorkspaceMode}
        />
      )}

      {loadState !== 'error' && (
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-12">
          <div className="lg:col-span-8">
            <MarketPulseSummary
              data={recommendationsData}
              error={recommendationsError}
              loading={loadState === 'loading'}
            />
          </div>
          <div className="lg:col-span-4">
            <AdvanceDeclineRing
              overview={intelligenceData?.market_overview}
              sessionDate={intelligenceData?.session_date}
            />
          </div>
        </div>
      )}

      {resolution.activeSource !== 'UNAVAILABLE' && (
        <>
          <div className="grid grid-cols-1 gap-3 lg:grid-cols-12">
            <div className="lg:col-span-6">
              <MarketHeatmapPanel movers={intelligenceData?.market_movers} />
            </div>
            <div className="lg:col-span-6">
              <TopMoversPanel movers={intelligenceData?.market_movers} />
            </div>
          </div>

          <SectorIndicesPanel indices={intelligenceData?.sector_indices} />
        </>
      )}

      {resolution.activeSource !== 'UNAVAILABLE' && (
        <MarketBreadthPanel
          resolution={resolution}
          intelligenceData={intelligenceData}
        />
      )}

      <IndexDetailsOhlcPanel />

      <WorkspaceModeSwitcher
        workspaceMode={workspaceMode}
        resolution={resolution}
        onSelectMode={setWorkspaceMode}
      />

      <MarketDataProvenance
        resolution={resolution}
        routingStatus={routingStatus}
        intelligenceData={intelligenceData}
        archiveSource={archiveSource}
        selectedDate={selectedDate}
        onArchiveSourceChange={setArchiveSource}
        onDateChange={setSelectedDate}
      />

      {loadState !== 'error' && (
        <TopWatchCandidates
          data={recommendationsData}
          error={recommendationsError}
        />
      )}
    </Card>
  );
}
