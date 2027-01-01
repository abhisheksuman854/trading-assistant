import { EmptyState, MetricCard, StatusIndicator } from '../../../components/shared';
import { Card } from '../../../components/ui';
import type { EquityRecommendationsResponse } from '../../../types';
import { DataFreshnessIndicator } from '../../brokers/components';

export interface MarketPulseSummaryProps {
  readonly data: EquityRecommendationsResponse | null;
  readonly error: string | null;
  readonly loading: boolean;
}

function readCount(counts: Record<string, number> | undefined, key: string): string {
  if (!counts) return 'Unavailable';
  const val = counts[key];
  return typeof val === 'number' && Number.isFinite(val) ? String(val) : '0';
}

export function MarketPulseSummary({ data, error, loading }: MarketPulseSummaryProps) {
  if (loading && !data && !error) {
    return (
      <Card subtle className="space-y-2" aria-label="Market Pulse & Opportunity Summary">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-bold text-text-primary">Market Pulse &amp; Opportunity Summary</h3>
          <StatusIndicator label="LOADING" variant="neutral" />
        </div>
        <p className="text-xs text-text-secondary">Loading verified recommendation summary...</p>
      </Card>
    );
  }

  if (error || !data || data.status === 'UNAVAILABLE') {
    return (
      <Card subtle className="space-y-2" aria-label="Market Pulse & Opportunity Summary">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-bold text-text-primary">Market Pulse &amp; Opportunity Summary</h3>
          <DataFreshnessIndicator freshness="UNAVAILABLE" />
        </div>
        <EmptyState
          title="Recommendation summary unavailable"
          description={
            error
              ? `Unable to load equity recommendations: ${error}`
              : 'No verified recommendation summary is available for the selected archive.'
          }
        />
      </Card>
    );
  }

  const regime = data.market_regime ? String(data.market_regime).toUpperCase() : 'UNAVAILABLE';
  const counts = data.decision_counts ?? data.counts;
  const source = data.data_source ?? 'PUBLIC_NSE_EOD';
  const archive = data.archive_source ?? '--';
  const sessionDate = data.session_date ?? 'Unavailable';
  const freshness = data.data_freshness ?? 'HISTORICAL_EOD';

  const regimeVariant = regime === 'UPTREND' ? 'info' : regime === 'RANGE' ? 'neutral' : 'warning';

  return (
    <Card subtle className="space-y-2 p-3" aria-label="Market Pulse & Opportunity Summary">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-bold text-text-primary">Market Pulse &amp; Opportunity Summary</h3>
          <StatusIndicator label={`Regime: ${regime}`} variant={regimeVariant} />
        </div>
        <DataFreshnessIndicator freshness={freshness} />
      </div>

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-5">
        <MetricCard label="BUY" value={readCount(counts, 'BUY')} detail="Actionable setups" />
        <MetricCard label="WATCH" value={readCount(counts, 'WATCH')} detail="Needs confirmation" />
        <MetricCard label="NO_TRADE" value={readCount(counts, 'NO_TRADE')} detail="Filtered out" />
        <MetricCard
          label="INSUFFICIENT_HISTORY"
          value={readCount(counts, 'INSUFFICIENT_HISTORY')}
          detail="Too few sessions"
        />
        <MetricCard label="UNAVAILABLE" value={readCount(counts, 'UNAVAILABLE')} detail="Missing data" />
      </div>

      {data.no_actionable_reason && (
        <p className="rounded-md border border-border bg-surface/60 px-3 py-2 text-xs text-text-primary">
          {data.no_actionable_reason}
        </p>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-text-secondary">
        <span>
          <b>WATCH</b> means a stock is worth monitoring for further confirmation — it is not a BUY recommendation.
        </span>
        <span className="font-mono">
          Source: {source} ({archive}) · Session: {sessionDate}
        </span>
      </div>
    </Card>
  );
}
