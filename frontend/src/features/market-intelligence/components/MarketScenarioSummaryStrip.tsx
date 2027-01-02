import { Badge, Button, Card } from '../../../components/ui';
import { DataFreshnessIndicator } from '../../brokers/components';
import { useWorkspaceStore } from '../../../stores/useWorkspaceStore';
import type { EquityRecommendationsResponse } from '../../../types/recommendation';

export interface MarketScenarioSummaryStripProps {
  readonly data: EquityRecommendationsResponse | null;
  readonly error?: string | null;
  readonly loading?: boolean;
}

export function MarketScenarioSummaryStrip({
  data,
  error,
  loading,
}: MarketScenarioSummaryStripProps) {
  const setActiveTab = useWorkspaceStore((s) => s.setActiveTab);

  const scenario = data?.market_scenario;
  const caps = data?.horizon_capabilities;
  const regime = scenario?.scenario_regime ?? data?.market_regime ?? 'UNAVAILABLE';
  const isUnavail = Boolean(error) || (!loading && (!data || data.status === 'UNAVAILABLE' || !scenario));
  const freshness = scenario?.data_freshness ?? data?.data_freshness ?? 'UNAVAILABLE';
  const source = scenario?.data_source ?? data?.data_source ?? 'UNAVAILABLE';
  const sessionDate = scenario?.session_date ?? data?.session_date ?? null;

  const regimeBadgeVariant =
    regime === 'UPTREND'
      ? 'success'
      : regime === 'UNAVAILABLE' || isUnavail
        ? 'neutral'
        : 'warning';

  return (
    <Card subtle className="space-y-2" aria-label="Market Scenario Summary">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-xs font-bold text-text-primary">Market Scenario</h3>
            <Badge variant={regimeBadgeVariant}>
              {isUnavail ? 'UNAVAILABLE' : regime}
            </Badge>
            <DataFreshnessIndicator freshness={isUnavail ? 'UNAVAILABLE' : freshness} />
          </div>
          <p className="font-mono text-[11px] text-text-muted">
            Source: {source} · Session: {sessionDate ?? 'Unavailable'}
          </p>
        </div>

        <Button
          variant="secondary"
          size="sm"
          onClick={() => setActiveTab('shortlist', 'opportunities')}
        >
          View Shortlisted Trades →
        </Button>
      </div>

      {loading && !data ? (
        <p className="text-xs text-text-secondary">Loading market scenario summary...</p>
      ) : isUnavail ? (
        <p className="text-xs text-text-secondary">
          Market scenario data is currently unavailable. Unavailable data is not a negative market signal.
        </p>
      ) : (
        <>
          <p className="text-xs text-text-secondary">
            {scenario?.summary ??
              'Market scenario summary is unavailable for this session.'}
          </p>
          <div className="flex flex-wrap gap-1.5 text-[10px]">
            <Badge variant="neutral">
              Intraday: {caps?.INTRADAY?.status ?? 'UNAVAILABLE'}
            </Badge>
            <Badge variant="neutral">
              Swing: {caps?.SWING?.status ?? 'UNAVAILABLE'}
            </Badge>
            <Badge variant="neutral">
              Positional: {caps?.POSITIONAL?.status ?? 'UNAVAILABLE'}
            </Badge>
          </div>
        </>
      )}
    </Card>
  );
}
