import { Badge, Button, Card } from '../../../components/ui';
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

  // Derived purely from existing production API fields — zero fabricated prices/targets/R:R
  const swingShort = item.multi_horizon?.horizons?.SWING_SHORT;
  const isShortResearch = swingShort?.direction === 'SHORT';
  const setupDirection = isBuy ? 'BUY' : isShortResearch ? 'SHORT RESEARCH' : 'WAIT';
  const setupDirectionVariant = isBuy ? 'success' : isShortResearch ? 'warning' : 'neutral';

  const brk = String(item.breakout_status ?? '');
  const setupStatus =
    decUpper === 'BUY'
      ? 'READY'
      : decUpper === 'INSUFFICIENT_HISTORY' || decUpper === 'UNAVAILABLE'
        ? 'INSUFFICIENT DATA'
        : decUpper === 'WATCH' &&
            (brk.startsWith('APPROACHING') || brk === 'EARLY_STRENGTH' || brk === 'CONFIRMED_20D_HIGH_BREAKOUT')
          ? 'APPROACHING'
          : 'BLOCKED';
  const setupStatusVariant =
    setupStatus === 'READY'
      ? 'success'
      : setupStatus === 'APPROACHING'
        ? 'info'
        : setupStatus === 'INSUFFICIENT DATA'
          ? 'neutral'
          : 'warning';

  const indEv = item.indicator_evidence;
  const rs20d = typeof indEv?.rs_vs_nifty_20d_pct === 'number' ? indEv.rs_vs_nifty_20d_pct : null;
  const volRatio = typeof indEv?.volume_ratio_vs_20d === 'number' ? indEv.volume_ratio_vs_20d : null;
  const setupEvidenceParts: string[] = [];
  if (brk) setupEvidenceParts.push(brk);
  if (rs20d !== null) setupEvidenceParts.push(`RS 20D: ${rs20d >= 0 ? '+' : ''}${rs20d.toFixed(2)}%`);
  if (volRatio !== null) setupEvidenceParts.push(`Vol: ${volRatio.toFixed(2)}x`);
  if (delivStatus === 'AVAILABLE' && delivPct !== null) {
    setupEvidenceParts.push(`Delivery: ${delivPct.toFixed(1)}%`);
  }

  const setupReason = isBuy
    ? item.explanation ?? 'All configured UPTREND breakout conditions are currently met (research-only).'
    : isShortResearch
      ? `Bearish relative weakness detected (research only — no production SELL).${rs20d !== null ? ` RS 20D is ${rs20d.toFixed(2)}%` : ''}${volRatio !== null ? ` on ${volRatio.toFixed(2)}x volume.` : '.'}`
      : item.decision_reason_code === 'DOWNTREND_REGIME_HOLD'
        ? `Strong stock-level breakout, held as WAIT because broader NIFTY 50 regime is ${item.market_regime ?? 'DOWNTREND'}.`
        : setupStatus === 'INSUFFICIENT DATA'
          ? 'Not enough valid historical EOD data to evaluate this setup.'
          : item.explanation ?? 'No actionable setup meets current rules.';

  const setupEntryTrigger = isBuy
    ? entryReqs[0] ?? 'All existing UPTREND breakout entry checks satisfied (Historical EOD).'
    : isShortResearch
      ? swingShort?.entry_condition ?? 'Confirmed breakdown with negative relative strength and volume confirmation.'
      : entryReqs[0] ?? 'Wait for confirmed 20D high breakout in an UPTREND market regime.';

  const setupInvalidation = isShortResearch
    ? swingShort?.invalidation_condition ?? 'Daily close reclaiming broken support or 20-day SMA.'
    : invalidations[0] ?? 'Unavailable (no active structural invalidation reference).';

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

      <Card subtle className="space-y-2.5 border-info/30 bg-info/5" aria-label={`Trade setup for ${item.symbol}`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="text-xs font-bold uppercase tracking-wide text-text-primary">
              Trade Setup
            </h4>
            <Badge variant={setupDirectionVariant}>{setupDirection}</Badge>
            <Badge variant={setupStatusVariant}>{setupStatus}</Badge>
          </div>
          <span className="font-mono text-[10px] text-text-muted">
            {item.data_freshness ?? 'HISTORICAL_EOD'} · {item.observation_date ?? 'Unavailable'} (Not live LTP)
          </span>
        </div>

        <p className="text-xs text-text-primary">{setupReason}</p>

        {setupEvidenceParts.length > 0 && (
          <p className="font-mono text-[11px] text-text-secondary">
            <b>Supporting evidence:</b> {setupEvidenceParts.join(' · ')}
          </p>
        )}

        <div className="grid grid-cols-1 gap-2 text-xs md:grid-cols-2">
          <div className="rounded border border-border bg-surface/60 p-2">
            <p className="text-[10px] font-bold uppercase tracking-wide text-text-muted">
              Entry Trigger
            </p>
            <p className="mt-0.5 text-text-primary">{setupEntryTrigger}</p>
          </div>
          <div className="rounded border border-border bg-surface/60 p-2">
            <p className="text-[10px] font-bold uppercase tracking-wide text-text-muted">
              Invalidation
            </p>
            <p className="mt-0.5 text-text-primary">{setupInvalidation}</p>
          </div>
        </div>

        <p className="font-mono text-[10px] text-text-muted">
          Risk/Reward: Unavailable (no fabricated target or stop-loss) · Missing evidence:{' '}
          {missing.length > 0 ? missing.join(', ') : 'None reported'}
          {isShortResearch ? ' · Production SELL disabled' : ''}
        </p>
      </Card>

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
                  <p className="font-mono text-[10px] text-text-muted break-words [overflow-wrap:anywhere]">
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
