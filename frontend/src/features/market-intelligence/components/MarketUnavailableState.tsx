import { EmptyState } from '../../../components/shared';
import { Button, Card } from '../../../components/ui';
import type { WorkspaceMode } from '../../../stores/useWorkspaceStore';
import type { WorkspaceResolution } from '../types/marketIntelligence';

export interface MarketUnavailableStateProps {
  readonly resolution: WorkspaceResolution;
  readonly onRetry: () => void;
  readonly onSwitchMode: (mode: WorkspaceMode) => void;
}

export function MarketUnavailableState({
  resolution,
  onRetry,
  onSwitchMode,
}: MarketUnavailableStateProps) {
  const title =
    resolution.requestedMode === 'LIVE_MARKET'
      ? 'Live data is not available'
      : 'Market data is currently unavailable';

  return (
    <Card subtle>
      <EmptyState
        title={title}
        description={resolution.reason}
        action={
          <div className="flex flex-wrap items-center justify-center gap-2">
            <Button variant="primary" size="sm" onClick={onRetry}>
              Retry
            </Button>
            {resolution.requestedMode === 'LIVE_MARKET' && resolution.historicalAvailable && (
              <Button
                variant="secondary"
                size="sm"
                onClick={() => onSwitchMode('HISTORICAL_EOD')}
              >
                View Historical EOD
              </Button>
            )}
          </div>
        }
      />
    </Card>
  );
}
