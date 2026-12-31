import type {
  MarketDataRoutingStatus,
  MarketIntelligenceResponse,
  ScanResponse,
} from '../../../types';
import type { WorkspaceResolution } from '../types/marketIntelligence';
import { IndexOverviewPanel } from './IndexOverviewPanel';
import { MarketBreadthPanel } from './MarketBreadthPanel';

export interface MarketOverviewPanelProps {
  readonly resolution: WorkspaceResolution;
  readonly routingStatus: MarketDataRoutingStatus | null;
  readonly scanData: ScanResponse | null;
  readonly intelligenceData: MarketIntelligenceResponse | null;
}

export function MarketOverviewPanel({
  resolution,
  routingStatus,
  scanData,
  intelligenceData,
}: MarketOverviewPanelProps) {
  return (
    <div className="space-y-4">
      <IndexOverviewPanel
        resolution={resolution}
        routingStatus={routingStatus}
        scanData={scanData}
        intelligenceData={intelligenceData}
      />
      <MarketBreadthPanel
        resolution={resolution}
        intelligenceData={intelligenceData}
      />
    </div>
  );
}
