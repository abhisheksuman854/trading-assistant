import { useState } from 'react';
import { Badge, Button, Card } from '../../../components/ui';
import { DataFreshnessIndicator } from '../../brokers/components';
import type { EquityRecommendationDetail, MarketContextInfo } from '../types/recommendations';
import { RecommendationDecisionBadge } from './RecommendationDecisionBadge';

export interface RecommendationDetailPanelProps {
  readonly item: EquityRecommendationDetail;
  readonly marketContext?: MarketContextInfo | null;
  readonly onClose: () => void;
}

type DetailTab = 'setup' | 'why' | 'missing';

export function RecommendationDetailPanel({
  item,
  marketContext,
  onClose,
}: RecommendationDetailPanelProps) {
  const [activeTab, setActiveTab] = useState<DetailTab>('setup');

  const tp = item.trade_plan;
  const swing = item.decision_timing?.swing;
  const decUpper = String(item.decision ?? '').toUpperCase();
  const isBuy = decUpper === 'BUY';
  const isWatch = decUpper === 'WATCH';
  const isInsufficient = decUpper === 'INSUFFICIENT_HISTORY' || decUpper === 'UNAVAILABLE';
  const px = item.last_eod_close ?? item.price_provenance?.price;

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

  const swingShort = item.multi_horizon?.horizons?.SWING_SHORT;
  const isShortResearch = swingShort?.direction === 'SHORT';

  // Prefer backend trade_plan; fall back safely to existing fields when viewing legacy payloads
  const setupDirection = isBuy ? 'BUY' : isShortResearch ? 'SHORT RESEARCH' : 'WAIT';
  const setupDirectionVariant = isBuy ? 'success' : isShortResearch ? 'warning' : 'neutral';
  const brk = String(item.breakout_status ?? '');
  const setupStatus =
    tp?.setup_status === 'INSUFFICIENT_DATA'
      ? 'INSUFFICIENT DATA'
      : tp?.setup_status
        ? tp.setup_status
        : isBuy
          ? 'READY'
          : isInsufficient
            ? 'INSUFFICIENT DATA'
            : isWatch &&
                (brk.startsWith('APPROACHING') ||
                  brk === 'EARLY_STRENGTH' ||
                  brk === 'CONFIRMED_20D_HIGH_BREAKOUT')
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

  const bannerTitle = isBuy
    ? 'BUY Opportunity (Research Only)'
    : isWatch
      ? 'WATCH — Awaiting Confirmation'
      : isInsufficient
        ? 'INSUFFICIENT DATA'
        : 'NO_TRADE — No Valid Setup';

  const rawScore =
    typeof tp?.setup_quality?.score === 'number'
      ? tp.setup_quality.score
      : typeof item.opportunity_ranking?.ranking_score === 'number'
        ? item.opportunity_ranking.ranking_score
        : null;
  const qualityLabel =
    tp?.setup_quality?.label ??
    (rawScore === null || isInsufficient
      ? 'Unavailable'
      : rawScore >= 70
        ? 'High'
        : rawScore >= 45
          ? 'Moderate'
          : 'Low');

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

  const setupReason = isShortResearch
    ? `Bearish relative weakness detected (research only — no production SELL).${rs20d !== null ? ` RS 20D is ${rs20d.toFixed(2)}%` : ''}${volRatio !== null ? ` on ${volRatio.toFixed(2)}x volume.` : '.'}`
    : tp?.beginner_summary
      ? tp.beginner_summary
      : isBuy
        ? item.explanation ?? 'All configured UPTREND breakout conditions are currently met (research-only).'
        : item.decision_reason_code === 'DOWNTREND_REGIME_HOLD'
          ? `Strong stock-level breakout, held as WAIT because broader NIFTY 50 regime is ${item.market_regime ?? 'DOWNTREND'}.`
          : setupStatus === 'INSUFFICIENT DATA'
            ? 'Not enough valid historical EOD data to evaluate this setup.'
            : item.explanation ?? 'No actionable setup meets current rules.';

  const entryReqs =
    swing?.next_upgrade_requirements && swing.next_upgrade_requirements.length > 0
      ? swing.next_upgrade_requirements
      : item.entry_condition
        ? [item.entry_condition]
        : [];
  const invalidations =
    swing?.invalidation_conditions && swing.invalidation_conditions.length > 0
      ? swing.invalidation_conditions
      : item.invalidation_condition
        ? [item.invalidation_condition]
        : [];

  const entryTriggerText =
    tp?.entry?.trigger ??
    (isShortResearch
      ? swingShort?.entry_condition ?? 'Confirmed breakdown with negative relative strength and volume confirmation.'
      : entryReqs[0] ?? 'Wait for confirmed 20D high breakout in an UPTREND market regime.');

  const invalidationText =
    tp?.invalidation?.condition ??
    (isShortResearch
      ? swingShort?.invalidation_condition ?? 'Daily close reclaiming broken support or 20-day SMA.'
      : invalidations[0] ?? 'Unavailable (no active structural invalidation reference).');

  const stopLossLevel = typeof tp?.stop_loss?.level === 'number' ? tp.stop_loss.level : null;
  const stopLossReason =
    tp?.stop_loss?.reason ??
    'The Swing Long strategy uses a 20-day SMA structural invalidation check and does not define a separate stop-loss order price.';

  const targetLevel = typeof tp?.target?.level === 'number' ? tp.target.level : null;
  const targetReason =
    tp?.target?.exit_rule ??
    tp?.target?.reason ??
    'Time exit after 5 trading sessions (close[t+5]) unless invalidated earlier.';

  const rrDisplay = tp?.risk_reward?.display ?? null;
  const rrReason =
    tp?.risk_reward?.reason ??
    'Risk/reward cannot be calculated without valid entry, stop-loss, and target prices.';

  const holdingLabel = tp?.holding_horizon?.label ?? '5 trading sessions (evaluation window)';
  const holdingNote =
    tp?.holding_horizon?.note ?? 'Evaluation horizon only — not a guaranteed outcome.';

  const supportingList =
    tp?.supporting_evidence && tp.supporting_evidence.length > 0
      ? tp.supporting_evidence
      : item.qualification_reasons && item.qualification_reasons.length > 0
        ? item.qualification_reasons
        : (swing?.supporting_evidence ?? []);

  const blockingList =
    tp?.blocking_evidence && tp.blocking_evidence.length > 0
      ? tp.blocking_evidence
      : [...(swing?.blocking_conditions ?? []), ...(item.rejection_reasons ?? [])];

  const missingStructured = tp?.missing_evidence ?? [];
  const missingRaw = item.missing_evidence ?? [];
  const isLive = tp?.is_live === true || String(item.data_freshness ?? '').toUpperCase() === 'LIVE';

  const tabClass = (tab: DetailTab) =>
    `px-3 py-1.5 text-xs font-semibold border-b-2 transition-colors whitespace-nowrap ${
      activeTab === tab
        ? 'border-brand text-brand'
        : 'border-transparent text-text-secondary hover:text-text-primary'
    }`;

  return (
    <Card className="space-y-4 border-brand/40" aria-label={`Recommendation details for ${item.symbol}`}>
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="font-mono text-base font-bold text-text-primary">
              Viewing details: {item.symbol}
            </h3>
            <RecommendationDecisionBadge decision={item.decision} />
            <DataFreshnessIndicator freshness={item.data_freshness ?? 'HISTORICAL_EOD'} />
          </div>
          <p className="font-mono text-[11px] text-text-secondary break-words [overflow-wrap:anywhere]">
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

      {/* Reference-aligned Tabs */}
      <div
        role="tablist"
        aria-label={`Details tabs for ${item.symbol}`}
        className="flex flex-wrap gap-1 border-b border-border overflow-x-auto"
      >
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'setup'}
          className={tabClass('setup')}
          onClick={() => setActiveTab('setup')}
        >
          Trade Setup
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'why'}
          className={tabClass('why')}
          onClick={() => setActiveTab('why')}
        >
          Why This Trade?
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'missing'}
          className={tabClass('missing')}
          onClick={() => setActiveTab('missing')}
        >
          Missing Evidence
        </button>
      </div>

      {/* Tab 1: Trade Setup */}
      {activeTab === 'setup' && (
        <Card subtle className="space-y-3 border-info/30 bg-surface-subtle" aria-label={`Trade setup for ${item.symbol}`}>
          <div
            className={`flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 ${
              isBuy
                ? 'border-success/40 bg-success/10'
                : isWatch
                  ? 'border-info/40 bg-info/10'
                  : 'border-border bg-surface/60'
            }`}
          >
            <div className="flex flex-wrap items-center gap-2">
              <h4 className="text-xs font-bold text-text-primary">{bannerTitle}</h4>
              <Badge variant={setupDirectionVariant}>{setupDirection}</Badge>
              <Badge variant={setupStatusVariant}>{setupStatus}</Badge>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              {typeof item.opportunity_ranking?.ranking_score === 'number' && (
                <span
                  className="rounded-md border border-border bg-surface px-2 py-0.5 font-mono text-[11px] font-semibold text-text-primary"
                  title="Relative shortlist priority score (0–100) including eligibility & lifecycle — not a win probability"
                >
                  Priority:{' '}
                  {typeof item.opportunity_ranking?.rank === 'number'
                    ? `#${item.opportunity_ranking.rank} · `
                    : ''}
                  {item.opportunity_ranking.ranking_score.toFixed(1)}/100
                </span>
              )}
              {rawScore !== null && !isInsufficient && (
                <span
                  className="rounded-md border border-border bg-surface px-2 py-0.5 font-mono text-[11px] font-semibold text-text-secondary"
                  title="Technical setup-quality score (0–100) before eligibility gate — not a probability of profit"
                >
                  Technical Setup: {rawScore.toFixed(1)}/100 ({qualityLabel})
                </span>
              )}
            </div>
          </div>

          <p className="text-xs text-text-primary leading-relaxed">{setupReason}</p>

          {setupEvidenceParts.length > 0 && (
            <p className="font-mono text-[11px] text-text-secondary break-words [overflow-wrap:anywhere]">
              <b>Evidence:</b> {setupEvidenceParts.join(' · ')}
            </p>
          )}

          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {/* Left column: Entry, Invalidation, Stop Loss, Target */}
            <div className="space-y-2 text-xs">
              <div className="rounded-lg border border-border bg-surface/70 p-2.5">
                <p className="text-[10px] font-bold uppercase tracking-wide text-info">
                  Entry Trigger
                </p>
                <p className="mt-0.5 text-text-primary break-words">{entryTriggerText}</p>
              </div>
              <div className="rounded-lg border border-border bg-surface/70 p-2.5">
                <p className="text-[10px] font-bold uppercase tracking-wide text-danger">
                  Invalidation
                </p>
                <p className="mt-0.5 text-text-primary break-words">{invalidationText}</p>
              </div>
              <div className="rounded-lg border border-border bg-surface/70 p-2.5">
                <p className="text-[10px] font-bold uppercase tracking-wide text-text-muted">
                  Stop Loss
                </p>
                <p className="mt-0.5 font-mono font-semibold text-text-primary">
                  {stopLossLevel !== null ? `₹${stopLossLevel.toFixed(2)}` : 'Unavailable'}
                </p>
                <p className="mt-0.5 text-[11px] text-text-secondary">{stopLossReason}</p>
              </div>
              <div className="rounded-lg border border-border bg-surface/70 p-2.5">
                <p className="text-[10px] font-bold uppercase tracking-wide text-text-muted">
                  Target
                </p>
                <p className="mt-0.5 font-mono font-semibold text-text-primary">
                  {targetLevel !== null ? `₹${targetLevel.toFixed(2)}` : 'Unavailable'}
                </p>
                <p className="mt-0.5 text-[11px] text-text-secondary">{targetReason}</p>
              </div>
            </div>

            {/* Right column: Risk/Reward, Expected Holding, Strategy */}
            <div className="space-y-2 text-xs">
              <div className="rounded-lg border border-border bg-surface/70 p-2.5">
                <p className="text-[10px] font-bold uppercase tracking-wide text-text-muted">
                  Risk / Reward
                </p>
                <p className="mt-0.5 font-mono text-sm font-bold text-text-primary">
                  {rrDisplay ?? 'Unavailable'}
                </p>
                <p className="mt-0.5 text-[11px] text-text-secondary">{rrReason}</p>
              </div>
              <div className="rounded-lg border border-border bg-surface/70 p-2.5">
                <p className="text-[10px] font-bold uppercase tracking-wide text-text-muted">
                  Expected Holding
                </p>
                <p className="mt-0.5 font-semibold text-text-primary">{holdingLabel}</p>
                <p className="mt-0.5 text-[11px] text-text-secondary">{holdingNote}</p>
              </div>
              <div className="rounded-lg border border-border bg-surface/70 p-2.5">
                <p className="text-[10px] font-bold uppercase tracking-wide text-text-muted">
                  Strategy
                </p>
                <div className="mt-1 flex flex-wrap items-center gap-1.5">
                  <Badge variant="info">{tp?.strategy_label ?? 'Swing Long (Production)'}</Badge>
                  {isShortResearch && <Badge variant="warning">Short Research-Only</Badge>}
                </div>
                <p className="mt-1 font-mono text-[10px] text-text-muted">
                  {tp?.strategy_id ?? item.strategy_version ?? 'eq_swing_breakout_v1'} · Relative score only (not win probability)
                </p>
              </div>
            </div>
          </div>

          {!isLive && (
            <div className="rounded-lg border border-info/30 bg-info/5 px-3 py-2 text-[11px] text-text-secondary">
              This is a historical EOD recommendation ({item.observation_date ?? 'session unavailable'}), not a live trade signal.
            </div>
          )}
        </Card>
      )}

      {/* Tab 2: Why This Trade? */}
      {activeTab === 'why' && (
        <Card subtle className="space-y-3" aria-label={`Why this trade for ${item.symbol}`}>
          <h4 className="text-xs font-bold text-text-primary">Why This Trade?</h4>

          {supportingList.length > 0 ? (
            <ul className="space-y-1.5 text-xs text-text-primary">
              {supportingList.map((reason, i) => (
                <li key={i} className="flex items-start gap-2">
                  <span className="mt-0.5 text-success font-bold" aria-hidden="true">✓</span>
                  <span className="break-words">{reason}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-xs text-text-secondary">
              No bullish supporting evidence currently meets Swing Long rules for {item.symbol}.
            </p>
          )}

          {blockingList.length > 0 && (
            <div className="space-y-1 rounded-lg border border-warning/30 bg-warning/5 p-2.5 text-xs">
              <p className="font-bold text-warning">What is holding this back</p>
              <ul className="space-y-1 text-text-secondary">
                {blockingList.map((b, i) => (
                  <li key={i} className="break-words">• {b}</li>
                ))}
              </ul>
            </div>
          )}

          {marketContext && (
            <p className="text-xs text-text-secondary">
              <b>Broad-Market Context:</b> {marketContext.summary ?? 'Unavailable.'} Market context alone does not confirm an individual trade.
            </p>
          )}

          <div className="rounded-lg border border-info/30 bg-info/5 p-3 space-y-1">
            <p className="text-[11px] font-bold text-info">In Simple Words:</p>
            <p className="text-xs text-text-primary leading-relaxed">
              {tp?.beginner_summary ?? setupReason}
            </p>
          </div>
        </Card>
      )}

      {/* Tab 3: Missing Evidence */}
      {activeTab === 'missing' && (
        <Card subtle className="space-y-3" aria-label={`Missing evidence for ${item.symbol}`}>
          <h4 className="text-xs font-bold text-text-primary">Missing Evidence</h4>

          {missingStructured.length > 0 ? (
            <ul className="space-y-2 text-xs">
              {missingStructured.map((m) => (
                <li key={m.code} className="rounded-lg border border-border bg-surface/70 p-2.5">
                  <p className="font-semibold text-text-primary">{m.label}</p>
                  <p className="mt-0.5 text-[11px] text-text-secondary">{m.impact}</p>
                </li>
              ))}
            </ul>
          ) : missingRaw.length > 0 ? (
            <ul className="list-disc space-y-1 pl-4 text-xs text-text-secondary">
              {missingRaw.map((m, i) => (
                <li key={i} className="break-words">{m}</li>
              ))}
            </ul>
          ) : (
            <p className="text-xs text-text-secondary">
              No major gaps. All key signals are available from historical data.
            </p>
          )}

          <div className="rounded-lg border border-border bg-surface/70 p-2.5 text-xs space-y-0.5">
            <p className="font-bold text-text-primary">Data Freshness</p>
            <p className="text-text-secondary">
              {isLive
                ? `Live session data (${item.observation_date ?? 'today'}).`
                : `Completed historical NSE EOD session (${item.observation_date ?? 'date unavailable'}). Not a live price.`}
            </p>
            <p className="font-mono text-[10px] text-text-muted">
              Delivery participation:{' '}
              {delivStatus === 'AVAILABLE' && delivPct !== null
                ? `${delivPct.toFixed(1)}% (AVAILABLE)`
                : delivStatus}
            </p>
          </div>

          <div className="rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-xs text-text-secondary">
            <b>Note:</b> Intraday trading is not available in this session. TradeLens never substitutes historical EOD data for live intraday prices.
          </div>
        </Card>
      )}

      {/* Multi-Horizon Strategy View (preserved from Phase 2I/2J/2L) */}
      {item.multi_horizon?.horizons && (
        <Card subtle className="space-y-2" aria-label="Multi-Horizon Breakdown">
          <h4 className="text-xs font-bold text-text-primary">
            Multi-Horizon Strategy View (Separate Directions & Horizons)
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
                  className="rounded-lg border border-border bg-surface/60 p-2.5 space-y-1 text-[11px]"
                >
                  <div className="flex flex-wrap items-center justify-between gap-1">
                    <span className="font-bold text-text-primary">{label}</span>
                    <div className="flex items-center gap-1">
                      <Badge variant={slot.direction === 'LONG' ? 'success' : slot.direction === 'SHORT' ? 'warning' : 'neutral'}>
                        {slot.direction ?? 'NO_TRADE'}
                      </Badge>
                      <Badge variant={slot.production_enabled ? 'info' : 'neutral'}>
                        {slot.production_enabled ? 'Production' : 'Research-Only'}
                      </Badge>
                    </div>
                  </div>
                  <p className="font-mono text-[10px] text-text-secondary break-words [overflow-wrap:anywhere]">
                    Strategy: {slot.strategy_id ?? 'Unavailable'} · Horizon:{' '}
                    {hw?.intended_horizon_sessions ? `${hw.intended_horizon_sessions} session(s)` : 'Unavailable'} ·
                    Holding:{' '}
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

      <div className="flex items-center justify-center rounded-lg border border-border bg-surface-subtle px-3 py-1.5 text-[11px] font-semibold text-text-secondary">
        Order Execution: DISABLED (Read-Only)
      </div>
    </Card>
  );
}
