import { Button, Card } from '../../../components/ui';
import { DataFreshnessIndicator } from '../../brokers/components';
import type { EquityRecommendationDetail, MarketContextInfo } from '../types/recommendations';
import { RecommendationDecisionBadge } from './RecommendationDecisionBadge';

export interface RecommendationDetailPanelProps {
  readonly item: EquityRecommendationDetail;
  readonly marketContext?: MarketContextInfo | null;
  readonly onClose: () => void;
}

export function RecommendationDetailPanel({
  item,
  marketContext,
  onClose,
}: RecommendationDetailPanelProps) {
  const swing = item.decision_timing?.swing;
  const whyReasons =
    item.qualification_reasons && item.qualification_reasons.length > 0
      ? item.qualification_reasons
      : (swing?.supporting_evidence ?? []);
  const entryReqs =
    swing?.next_upgrade_requirements && swing.next_upgrade_requirements.length > 0
      ? swing.next_upgrade_requirements
      : item.entry_condition
        ? [item.entry_condition]
        : [];
  const blocking = swing?.blocking_conditions ?? [];
  const invalidations =
    swing?.invalidation_conditions && swing.invalidation_conditions.length > 0
      ? swing.invalidation_conditions
      : item.invalidation_condition
        ? [item.invalidation_condition]
        : [];
  const rejectReasons = item.rejection_reasons ?? [];
  const riskFlags = item.risk_flags ?? [];
  const missing = item.missing_evidence ?? [];
  const px = item.last_eod_close ?? item.price_provenance?.price;
  const decUpper = String(item.decision ?? '').toUpperCase();
  const isWatch = decUpper === 'WATCH';
  const isBuy = decUpper === 'BUY';
  const delivInfo = item.opportunity_ranking?.delivery_quality;
  const delivStatus =
    delivInfo?.status ??
    (typeof item.opportunity_ranking?.factor_breakdown?.delivery_status === 'string'
      ? item.opportunity_ranking.factor_breakdown.delivery_status
      : 'UNAVAILABLE');
  const delivPct =
    typeof delivInfo?.delivery_pct === 'number'
      ? delivInfo.delivery_pct
      : typeof item.opportunity_ranking?.factor_breakdown?.delivery_pct === 'number'
        ? item.opportunity_ranking.factor_breakdown.delivery_pct
        : null;

  return (
    <Card className="space-y-4 border-brand/40" aria-label={`Recommendation details for ${item.symbol}`}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="font-mono text-base font-bold text-text-primary">
              Viewing details: {item.symbol}
            </h3>
            <RecommendationDecisionBadge decision={item.decision} />
            <DataFreshnessIndicator freshness={item.data_freshness ?? 'HISTORICAL_EOD'} />
          </div>
          <p className="font-mono text-[11px] text-text-secondary">
            Data reference: {item.data_freshness ?? 'HISTORICAL_EOD'} · Price:{' '}
            {typeof px === 'number' ? `₹${px.toFixed(2)}` : 'Unavailable'} · Session:{' '}
            {item.observation_date ?? 'Unavailable'} · Source: {item.data_source ?? 'PUBLIC_NSE_EOD'}
            {item.strategy_version ? ` · Strategy: ${item.strategy_version}` : ''}
          </p>
          {item.price_provenance?.staleness_warning && (
            <p className="text-[11px] text-warning">{item.price_provenance.staleness_warning}</p>
          )}
        </div>
        <Button
          variant="ghost"
          size="sm"
          aria-label={`Hide details for ${item.symbol}`}
          onClick={onClose}
        >
          Close Details
        </Button>
      </div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <Card subtle className="space-y-1.5">
          <h4 className="text-xs font-bold text-text-primary">
            {isWatch ? 'Why this stock is on the watchlist' : '1. Current Decision & Why'}
          </h4>
          <RecommendationDecisionBadge decision={item.decision} showDescription />
          {item.explanation && <p className="text-xs text-text-primary">{item.explanation}</p>}
          {whyReasons.length > 0 && (
            <ul className="list-disc space-y-0.5 pl-4 text-xs text-text-secondary">
              {whyReasons.map((r, i) => (
                <li key={i}>{r}</li>
              ))}
            </ul>
          )}
        </Card>

        <Card subtle className="space-y-3">
          <div className="space-y-1">
            <h4 className="text-xs font-bold text-text-primary">
              {isWatch
                ? 'What must happen before considering entry'
                : isBuy
                  ? 'Confirmed setup & entry conditions (Read-Only)'
                  : 'Entry & setup requirements'}
            </h4>
            {entryReqs.length > 0 ? (
              <ul className="list-disc space-y-0.5 pl-4 text-xs text-text-secondary">
                {entryReqs.map((req, i) => (
                  <li key={i}>{req}</li>
                ))}
              </ul>
            ) : (
              <p className="text-xs text-text-secondary">
                {missing.length > 0
                  ? `Unavailable due to missing evidence (${missing.join(', ')}).`
                  : isWatch
                    ? 'Awaiting additional market confirmation; not ready for entry.'
                    : 'Not applicable for current decision.'}
              </p>
            )}
          </div>

          <div className="space-y-1">
            <h4 className="text-xs font-bold text-danger">What would invalidate this setup</h4>
            {invalidations.length > 0 ? (
              <ul className="list-disc space-y-0.5 pl-4 text-xs text-text-secondary">
                {invalidations.map((inv, i) => (
                  <li key={i}>{inv}</li>
                ))}
              </ul>
            ) : (
              <p className="text-xs text-text-secondary">
                {missing.length > 0
                  ? `Structural invalidation level unavailable (${missing.join(', ')}).`
                  : 'No structural invalidation level available for this decision.'}
              </p>
            )}
          </div>
        </Card>
      </div>

      <Card subtle className="space-y-1.5">
        <h4 className="text-xs font-bold text-text-primary">5. Why TradeLens May Advise Not Trading</h4>
        <p className="font-mono text-[11px] text-text-secondary">
          Delivery participation:{' '}
          {delivStatus === 'AVAILABLE' && delivPct !== null
            ? `${delivPct.toFixed(1)}% (AVAILABLE)`
            : delivStatus}
        </p>
        {marketContext && (
          <p className="text-xs text-text-secondary">
            <b>Broad-Market Context ({marketContext.breadth_regime ?? 'UNAVAILABLE'}):</b>{' '}
            {marketContext.summary ?? 'Unavailable.'} Context alone does not confirm an individual trade.
          </p>
        )}
        {blocking.length === 0 && rejectReasons.length === 0 && riskFlags.length === 0 && missing.length === 0 ? (
          <p className="text-xs text-text-secondary">No additional blocking reasons reported.</p>
        ) : (
          <div className="space-y-1 text-xs text-text-secondary">
            {blocking.map((b, i) => (
              <p key={`b-${i}`} className="text-warning">• Blocking: {b}</p>
            ))}
            {rejectReasons.map((r, i) => (
              <p key={`r-${i}`} className="text-danger">• Rejected: {r}</p>
            ))}
            {riskFlags.length > 0 && (
              <p>• Risk flags: {riskFlags.join(', ')}</p>
            )}
            {missing.length > 0 && (
              <p>• Missing evidence: {missing.join(', ')}</p>
            )}
          </div>
        )}
        <p className="font-mono text-[10px] text-text-muted">
          Stop-loss / target references: Unavailable (TradeLens does not fabricate order prices or win probabilities).
        </p>
      </Card>

      {item.multi_horizon?.horizons && (
        <Card subtle className="space-y-2" aria-label="Multi-Horizon Breakdown">
          <h4 className="text-xs font-bold text-text-primary">
            6. Multi-Horizon Strategy View (Separate Directions & Horizons)
          </h4>
          <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
            {(
              [
                ['SWING LONG', item.multi_horizon.horizons.SWING_LONG],
                ['SWING SHORT (Research Only)', item.multi_horizon.horizons.SWING_SHORT],
                ['INTRADAY', item.multi_horizon.horizons.INTRADAY],
                ['POSITIONAL', item.multi_horizon.horizons.POSITIONAL],
              ] as const
            ).map(([label, slot]) => {
              if (!slot) return null;
              const hw = slot.expected_holding_window;
              return (
                <div
                  key={label}
                  className="space-y-1 rounded-lg border border-border bg-surface/50 p-2.5 text-[11px]"
                >
                  <div className="flex flex-wrap items-center justify-between gap-1">
                    <span className="font-bold text-text-primary">{label}</span>
                    <span className="font-mono text-[10px] text-text-secondary">
                      {slot.direction ?? 'NO_TRADE'} ·{' '}
                      {slot.production_enabled ? 'Production' : 'Research-Only'}
                    </span>
                  </div>
                  <p className="font-mono text-[10px] text-text-muted">
                    Strategy: {slot.strategy_id ?? 'Unavailable'} · Horizon:{' '}
                    {hw?.intended_horizon_sessions ?? '--'} session(s) · Holding:{' '}
                    {typeof hw?.historical_median_holding_sessions === 'number'
                      ? `${hw.historical_median_holding_sessions}d median`
                      : hw?.status ?? 'EXPECTED_HOLDING_PERIOD_UNAVAILABLE'}
                  </p>
                  {slot.entry_condition && (
                    <p className="text-text-secondary">
                      <b>Entry:</b> {slot.entry_condition}
                    </p>
                  )}
                  {slot.invalidation_condition && (
                    <p className="text-text-secondary">
                      <b>Invalidation:</b> {slot.invalidation_condition}
                    </p>
                  )}
                  {slot.exit_condition && (
                    <p className="text-text-secondary">
                      <b>Exit:</b> {slot.exit_condition}
                    </p>
                  )}
                  <p className="font-mono text-[10px] text-text-muted">
                    R:R: {typeof slot.risk_reward_ratio === 'number' ? slot.risk_reward_ratio : 'Unavailable'} ·{' '}
                    Validation: {slot.validation_status ?? 'Unavailable'} · Freshness:{' '}
                    {slot.data_freshness ?? 'Unavailable'}
                  </p>
                </div>
              );
            })}
          </div>
        </Card>
      )}
    </Card>
  );
}
