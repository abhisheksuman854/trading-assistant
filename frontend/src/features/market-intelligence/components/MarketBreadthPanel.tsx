import { EmptyState, MetricCard } from '../../../components/shared';
import { Card } from '../../../components/ui';
import type { MarketIntelligenceResponse } from '../../../types';
import { DataFreshnessIndicator } from '../../brokers/components';
import type { WorkspaceResolution } from '../types/marketIntelligence';

export interface MarketBreadthPanelProps {
  readonly resolution: WorkspaceResolution;
  readonly intelligenceData: MarketIntelligenceResponse | null;
}

function fmtPct(val: number | null | undefined): string {
  return typeof val === 'number' && Number.isFinite(val) ? `${val}%` : 'Insufficient history';
}

export function MarketBreadthPanel({
  resolution,
  intelligenceData,
}: MarketBreadthPanelProps) {
  if (resolution.activeSource === 'LIVE_MARKET') {
    return (
      <Card subtle className="space-y-2" aria-label="Market Breadth">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-bold text-text-primary">Market Breadth</h3>
          <DataFreshnessIndicator freshness="UNAVAILABLE" />
        </div>
        <EmptyState
          title="Live market-wide breadth unavailable"
          description="Live broker feeds provide subscribed symbol ticks only. Switch to Historical EOD to inspect full-universe NSE advance/decline and moving-average breadth."
        />
      </Card>
    );
  }

  const ov = intelligenceData?.market_overview;
  if (!ov) {
    return (
      <Card subtle className="space-y-2" aria-label="Market Breadth">
        <h3 className="text-sm font-bold text-text-primary">Market Breadth</h3>
        <EmptyState
          title="Market breadth unavailable"
          description="No historical market overview data is available for the selected archive."
        />
      </Card>
    );
  }

  const sourceNote = `PUBLIC_NSE_EOD (${intelligenceData?.archive_source ?? '--'}) · Session: ${intelligenceData?.session_date ?? '--'}`;

  return (
    <Card subtle className="space-y-3" aria-label="Market Breadth">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-bold text-text-primary">Market Breadth &amp; Participation (Historical EOD)</h3>
        <DataFreshnessIndicator freshness="HISTORICAL_EOD" />
      </div>

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
        <MetricCard
          label="Advance / Decline"
          value={`${ov.advances ?? '--'} Adv / ${ov.declines ?? '--'} Dec / ${ov.unchanged ?? '--'} Unch`}
          detail={`A/D Ratio: ${ov.advance_decline_ratio ?? 'N/A'} · Advancing: ${ov.pct_advancing ?? 'N/A'}%`}
        />
        <MetricCard
          label="Moving Average Breadth"
          value={`20-DMA: ${fmtPct(ov.pct_above_20_sma)}`}
          detail={`5-DMA: ${fmtPct(ov.pct_above_5_sma)} · 50-DMA: ${fmtPct(ov.pct_above_50_sma)}`}
        />
        <MetricCard
          label="20-Day Highs / Lows"
          value={
            ov.new_20d_closing_highs !== null && ov.new_20d_closing_highs !== undefined
              ? `${ov.new_20d_closing_highs} High / ${ov.new_20d_closing_lows ?? 0} Low`
              : 'Insufficient history'
          }
          detail={
            ov.window_lookback_sessions
              ? `Proxy (${ov.window_lookback_sessions}d): ${ov.new_window_closing_highs ?? 0} H / ${ov.new_window_closing_lows ?? 0} L`
              : 'Requires 20+ sessions'
          }
        />
        <MetricCard
          label="Market Participation"
          value={`${ov.eligible_count ?? '--'} Eligible / ${ov.excluded_count ?? '--'} Excluded`}
          detail={`Zero-vol: ${ov.zero_or_missing_volume_count ?? 0} · Sessions: ${ov.available_history_sessions ?? '--'}`}
        />
      </div>

      <p className="font-mono text-[11px] text-text-secondary">
        Provenance: {sourceNote} — Historical EOD data, never labelled LIVE.
      </p>
    </Card>
  );
}
