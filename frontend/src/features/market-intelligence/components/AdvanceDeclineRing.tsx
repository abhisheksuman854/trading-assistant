import { EmptyState } from '../../../components/shared';
import { Card } from '../../../components/ui';
import type { MarketOverviewData } from '../../../types';
import { DataFreshnessIndicator } from '../../brokers/components';

export interface AdvanceDeclineRingProps {
  readonly overview: MarketOverviewData | null | undefined;
  readonly sessionDate?: string | null;
}

const RADIUS = 42;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;

export function AdvanceDeclineRing({ overview, sessionDate }: AdvanceDeclineRingProps) {
  const adv = overview?.advances;
  const dec = overview?.declines;
  const unch = overview?.unchanged;
  const hasCounts =
    typeof adv === 'number' &&
    typeof dec === 'number' &&
    typeof unch === 'number' &&
    Number.isFinite(adv) &&
    Number.isFinite(dec) &&
    Number.isFinite(unch);

  const total = hasCounts ? adv + dec + unch : 0;
  const eligible = overview?.eligible_count ?? (total > 0 ? total : null);
  const excluded = overview?.excluded_count ?? null;

  if (!hasCounts || total <= 0) {
    return (
      <Card subtle className="space-y-2 p-3" aria-label="Advance Decline Ring Gauge">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-bold text-text-primary">Advance / Decline</h3>
          <DataFreshnessIndicator freshness="UNAVAILABLE" />
        </div>
        <EmptyState
          title="Breadth unavailable"
          description="No verified advancing/declining counts are available for this session."
        />
      </Card>
    );
  }

  const advFrac = adv / total;
  const decFrac = dec / total;
  const unchFrac = unch / total;
  const advLen = advFrac * CIRCUMFERENCE;
  const decLen = decFrac * CIRCUMFERENCE;
  const unchLen = unchFrac * CIRCUMFERENCE;
  const pctAdv =
    typeof overview?.pct_advancing === 'number' && Number.isFinite(overview.pct_advancing)
      ? overview.pct_advancing
      : advFrac * 100;

  return (
    <Card subtle className="space-y-2 p-3" aria-label="Advance Decline Ring Gauge">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-bold text-text-primary">Advance / Decline</h3>
        <DataFreshnessIndicator freshness="HISTORICAL_EOD" />
      </div>

      <div className="flex flex-wrap items-center gap-4">
        <div className="relative h-28 w-28 shrink-0">
          <svg
            viewBox="0 0 100 100"
            className="h-28 w-28 -rotate-90"
            role="img"
            aria-label={`Advance Decline Breakdown: ${adv} advancing (${pctAdv.toFixed(1)}%), ${dec} declining, ${unch} unchanged out of ${total} total`}
          >
            <circle cx="50" cy="50" r={RADIUS} fill="none" strokeWidth="10" className="stroke-surface-hover" />
            <circle
              cx="50"
              cy="50"
              r={RADIUS}
              fill="none"
              strokeWidth="10"
              strokeDasharray={`${advLen} ${CIRCUMFERENCE}`}
              strokeDashoffset={0}
              className="stroke-success"
            />
            <circle
              cx="50"
              cy="50"
              r={RADIUS}
              fill="none"
              strokeWidth="10"
              strokeDasharray={`${decLen} ${CIRCUMFERENCE}`}
              strokeDashoffset={-advLen}
              className="stroke-danger"
            />
            <circle
              cx="50"
              cy="50"
              r={RADIUS}
              fill="none"
              strokeWidth="10"
              strokeDasharray={`${unchLen} ${CIRCUMFERENCE}`}
              strokeDashoffset={-(advLen + decLen)}
              className="stroke-text-muted"
            />
          </svg>
          <div className="absolute inset-0 flex flex-col items-center justify-center text-center">
            <span className="font-mono text-sm font-bold text-text-primary tabular-nums">
              {pctAdv.toFixed(1)}%
            </span>
            <span className="text-[10px] text-text-secondary">Advancing</span>
          </div>
        </div>

        <div className="min-w-0 flex-1 space-y-1 font-mono text-xs tabular-nums">
          <div className="flex items-center justify-between gap-2">
            <span className="text-success">Advancing</span>
            <span className="font-bold text-text-primary">{adv}</span>
          </div>
          <div className="flex items-center justify-between gap-2">
            <span className="text-danger">Declining</span>
            <span className="font-bold text-text-primary">{dec}</span>
          </div>
          <div className="flex items-center justify-between gap-2">
            <span className="text-text-secondary">Unchanged</span>
            <span className="font-bold text-text-primary">{unch}</span>
          </div>
          <div className="border-t border-border/60 pt-1 text-[11px] text-text-secondary">
            <span>Eligible: {eligible ?? '--'}</span>
            {excluded !== null && <span> · Excluded: {excluded}</span>}
          </div>
          {overview?.advance_decline_ratio !== null && overview?.advance_decline_ratio !== undefined && (
            <div className="text-[10px] text-text-secondary">
              A/D Ratio: {overview.advance_decline_ratio}
              {sessionDate ? ` · ${sessionDate}` : ''}
            </div>
          )}
        </div>
      </div>
    </Card>
  );
}
