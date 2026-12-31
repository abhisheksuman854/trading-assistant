import { EmptyState, MetricCard } from '../../../components/shared';
import { Card } from '../../../components/ui';
import type {
  MarketDataRoutingStatus,
  MarketIndexQuote,
  MarketIntelligenceResponse,
  ScanResponse,
} from '../../../types';
import { DataFreshnessIndicator } from '../../brokers/components';
import { formatTimestamp } from '../../brokers/utils/brokerPresentation';
import type { WorkspaceResolution } from '../types/marketIntelligence';

export interface IndexOverviewPanelProps {
  readonly resolution: WorkspaceResolution;
  readonly routingStatus: MarketDataRoutingStatus | null;
  readonly scanData: ScanResponse | null;
  readonly intelligenceData: MarketIntelligenceResponse | null;
}

function formatIndexPrice(quote: MarketIndexQuote | undefined): string {
  if (!quote) return 'Unavailable';
  const val = quote.value ?? quote.ltp ?? quote.close;
  return typeof val === 'number' && Number.isFinite(val) ? val.toLocaleString('en-IN') : 'Unavailable';
}

function formatOhlc(quote: MarketIndexQuote | undefined): string {
  if (!quote) return 'No index observation available.';
  const parts: string[] = [];
  if (typeof quote.previous_close === 'number') parts.push(`Prev: ${quote.previous_close.toLocaleString('en-IN')}`);
  if (typeof quote.open === 'number') parts.push(`O: ${quote.open}`);
  if (typeof quote.high === 'number') parts.push(`H: ${quote.high}`);
  if (typeof quote.low === 'number') parts.push(`L: ${quote.low}`);
  if (typeof quote.change_pts === 'number') {
    const sign = quote.change_pts >= 0 ? '+' : '';
    parts.push(`${sign}${quote.change_pts.toFixed(2)}`);
  }
  if (typeof quote.change_pct === 'number') {
    const sign = quote.change_pct >= 0 ? '+' : '';
    parts.push(`Chg: ${sign}${quote.change_pct.toFixed(2)}%`);
  }
  return parts.length > 0 ? parts.join(' · ') : 'Observation recorded.';
}

export function IndexOverviewPanel({
  resolution,
  routingStatus,
  scanData,
  intelligenceData,
}: IndexOverviewPanelProps) {
  const isLive = resolution.activeSource === 'LIVE_MARKET';
  const freshness = isLive ? (routingStatus?.freshness_state ?? 'LIVE') : 'HISTORICAL_EOD';
  const sourceLabel = isLive
    ? (routingStatus?.active_live_source ?? scanData?.data_source ?? 'Selected Broker')
    : `PUBLIC_NSE_EOD (${intelligenceData?.archive_source ?? '--'})`;
  const sessionLabel = isLive
    ? formatTimestamp(routingStatus?.latest_observation_timestamp ?? scanData?.server_time)
    : (intelligenceData?.session_date ?? '--');

  if (isLive) {
    const liveIndices = scanData?.indices ?? [];
    return (
      <Card subtle className="space-y-3" aria-label="Index Overview">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-bold text-text-primary">Index Overview (Live Market)</h3>
          <DataFreshnessIndicator freshness={freshness} />
        </div>

        {liveIndices.length === 0 ? (
          <EmptyState
            title="Live index quotes unavailable"
            description="Selected broker is ready, but no live index snapshot was returned."
          />
        ) : (
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {liveIndices.map((idx, i) => {
              const quote = idx as MarketIndexQuote;
              const name = quote.name ?? quote.symbol ?? `Index ${i + 1}`;
              const idxSource = quote.data_source ?? sourceLabel;
              const idxUpdated = quote.last_updated_at
                ? formatTimestamp(quote.last_updated_at)
                : quote.timestamp
                  ? formatTimestamp(quote.timestamp)
                  : sessionLabel;
              return (
                <MetricCard
                  key={name}
                  label={name}
                  value={formatIndexPrice(quote)}
                  detail={`${formatOhlc(quote)} · Source: ${idxSource} · Updated: ${idxUpdated}`}
                />
              );
            })}
          </div>
        )}
      </Card>
    );
  }

  const snap = intelligenceData?.market_overview?.index_snapshot ?? {};
  const nifty50 = snap['Nifty 50'];
  const niftyBank = snap['Nifty Bank'];

  return (
    <Card subtle className="space-y-3" aria-label="Index Overview">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-bold text-text-primary">Index Overview (Historical EOD)</h3>
        <DataFreshnessIndicator freshness="HISTORICAL_EOD" />
      </div>

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        <MetricCard
          label="NIFTY 50"
          value={formatIndexPrice(nifty50)}
          detail={`${formatOhlc(nifty50)} · Source: ${sourceLabel} · Session: ${sessionLabel}`}
        />
        <MetricCard
          label="NIFTY BANK"
          value={formatIndexPrice(niftyBank)}
          detail={`${formatOhlc(niftyBank)} · Source: ${sourceLabel} · Session: ${sessionLabel}`}
        />
      </div>
    </Card>
  );
}
