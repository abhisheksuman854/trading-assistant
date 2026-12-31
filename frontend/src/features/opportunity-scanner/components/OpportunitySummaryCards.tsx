import { MetricCard } from '../../../components/shared';
import type { OpportunityLifecycleResponse } from '../../../types';

export interface OpportunitySummaryCardsProps {
  readonly lifecycleData: OpportunityLifecycleResponse | null;
  readonly decisionCounts: Record<string, number> | null;
  readonly marketRegime: string | null;
  readonly noActionableReason: string | null;
}

export function OpportunitySummaryCards({
  lifecycleData,
  decisionCounts,
  marketRegime,
  noActionableReason,
}: OpportunitySummaryCardsProps) {
  const sc = lifecycleData?.state_counts ?? {};
  const dc = decisionCounts ?? {};

  return (
    <div className="space-y-2.5">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-6">
        <MetricCard
          label="Total Assessed"
          value={lifecycleData?.total_assessed ?? '--'}
          detail={`Regime: ${marketRegime ?? lifecycleData?.market_regime ?? 'Unavailable'}`}
        />
        <MetricCard
          label="BUY / WATCH / NO_TRADE"
          value={`${dc.BUY ?? 0} / ${dc.WATCH ?? 0} / ${dc.NO_TRADE ?? 0}`}
          detail="Equity recommendation counts"
        />
        <MetricCard
          label="Developing"
          value={sc.DEVELOPING ?? 0}
          detail="Setup forming"
        />
        <MetricCard
          label="Confirmed"
          value={sc.CONFIRMED ?? 0}
          detail="Criteria met"
        />
        <MetricCard
          label="Weakening / Invalidated"
          value={`${sc.WEAKENING ?? 0} / ${sc.INVALIDATED ?? 0}`}
          detail="Deteriorating or failed"
        />
        <MetricCard
          label="Insufficient / Unavailable"
          value={`${sc.INSUFFICIENT_DATA ?? 0} / ${sc.UNAVAILABLE ?? 0}`}
          detail="Missing history or data"
        />
      </div>

      {noActionableReason && (
        <div
          className="rounded-lg border border-info/30 bg-info/5 px-3 py-2 text-xs text-text-primary"
          role="status"
        >
          <b>Why 0 BUY signals:</b> {noActionableReason}
        </div>
      )}
    </div>
  );
}
