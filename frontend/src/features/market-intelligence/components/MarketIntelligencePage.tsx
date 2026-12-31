import { ErrorState, LoadingState, PageHeader, StatusIndicator } from '../../../components/shared';
import { Button, Card } from '../../../components/ui';
import { useMarketIntelligence } from '../hooks/useMarketIntelligence';
import { MarketDataProvenance } from './MarketDataProvenance';
import { MarketOverviewPanel } from './MarketOverviewPanel';
import { MarketSessionStatus } from './MarketSessionStatus';
import { MarketUnavailableState } from './MarketUnavailableState';
import { WorkspaceModeSwitcher } from './WorkspaceModeSwitcher';

export function MarketIntelligencePage() {
  const {
    routingStatus,
    scanData,
    intelligenceData,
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
    <Card className="space-y-4">
      <PageHeader
        title="Market Intelligence"
        subtitle="Clear view of market session status, live vs historical EOD workspace mode, data provenance, and NSE market breadth."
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

      {resolution.activeSource !== 'UNAVAILABLE' && (
        <MarketOverviewPanel
          resolution={resolution}
          routingStatus={routingStatus}
          scanData={scanData}
          intelligenceData={intelligenceData}
        />
      )}
    </Card>
  );
}
