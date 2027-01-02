import { Badge, Card } from '../../../components/ui';
import { DataFreshnessIndicator } from '../../brokers/components';
import type { HorizonCapabilitiesPayload, MarketScenarioPayload } from '../types/recommendations';

export interface MarketScenarioCardProps {
  readonly scenario: MarketScenarioPayload;
  readonly horizonCapabilities?: HorizonCapabilitiesPayload | null;
}

const STRATEGY_ROWS: ReadonlyArray<{
  readonly key: 'bullish_cash' | 'bearish_cash' | 'sideways_cash' | 'futures' | 'options';
  readonly label: string;
}> = [
  { key: 'bullish_cash', label: 'Bullish Cash' },
  { key: 'bearish_cash', label: 'Bearish Cash' },
  { key: 'sideways_cash', label: 'Sideways Cash' },
  { key: 'futures', label: 'Futures' },
  { key: 'options', label: 'Options' },
];

export function MarketScenarioCard({
  scenario,
  horizonCapabilities,
}: MarketScenarioCardProps) {
  const strategies = scenario.strategies ?? {};
  const matrix = scenario.data_availability_matrix;
  const evidence = scenario.supporting_evidence ?? [];

  return (
    <Card subtle className="space-y-3" aria-label="Market Scenario Intelligence">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="text-xs font-bold text-text-primary">Market Scenario Intelligence</h4>
            <Badge variant={scenario.scenario_regime === 'UPTREND' ? 'success' : 'warning'}>
              {scenario.scenario_regime ?? 'UNAVAILABLE'}
            </Badge>
          </div>
          <p className="font-mono text-[11px] text-text-muted">
            Source: {scenario.data_source ?? 'PUBLIC_NSE_EOD'} · Session:{' '}
            {scenario.session_date ?? 'Unavailable'}
          </p>
        </div>
        <DataFreshnessIndicator freshness={scenario.data_freshness ?? 'HISTORICAL_EOD'} />
      </div>

      {scenario.summary && <p className="text-xs text-text-secondary">{scenario.summary}</p>}

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-5">
        {STRATEGY_ROWS.map(({ key, label }) => {
          const st = strategies[key];
          const prod = st?.production_enabled === true;
          return (
            <div
              key={key}
              className="space-y-1 rounded-lg border border-border bg-surface/50 p-2"
            >
              <div className="flex flex-wrap items-center justify-between gap-1">
                <span className="text-[11px] font-bold text-text-primary">{label}</span>
                <Badge variant={prod ? 'info' : 'neutral'}>
                  {prod ? 'Production' : 'Research / Off'}
                </Badge>
              </div>
              <p className="break-words font-mono text-[10px] text-text-secondary">
                {st?.status ?? 'UNAVAILABLE'}
              </p>
            </div>
          );
        })}
      </div>

      {horizonCapabilities && (
        <div className="flex flex-wrap gap-2 text-[11px]">
          <Badge variant="neutral">
            INTRADAY: {horizonCapabilities.INTRADAY?.status ?? 'UNAVAILABLE'}
          </Badge>
          <Badge variant="neutral">
            SWING: {horizonCapabilities.SWING?.status ?? 'UNAVAILABLE'}
          </Badge>
          <Badge variant="neutral">
            POSITIONAL: {horizonCapabilities.POSITIONAL?.status ?? 'UNAVAILABLE'}
          </Badge>
        </div>
      )}

      {(evidence.length > 0 || matrix) && (
        <details className="rounded-lg border border-border bg-surface/30 px-3 py-2 text-[11px] text-text-secondary">
          <summary className="cursor-pointer font-semibold text-text-primary">
            Evidence & Data Availability Matrix
          </summary>
          <div className="mt-1.5 space-y-1">
            {evidence.map((line, i) => (
              <p key={i}>• {line}</p>
            ))}
            {matrix && (
              <div className="grid grid-cols-1 gap-1 pt-1 font-mono text-[10px] sm:grid-cols-2">
                {Object.entries(matrix).map(([k, v]) => (
                  <p key={k}>
                    {k}: <span className="text-text-primary">{v}</span>
                  </p>
                ))}
              </div>
            )}
          </div>
        </details>
      )}
    </Card>
  );
}
