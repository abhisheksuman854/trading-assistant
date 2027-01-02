import { Badge, Card } from '../../../components/ui';
import type { EquityRecommendationsPayload } from '../types/recommendations';

export interface ShadowValidationSummaryCardProps {
  readonly validation: NonNullable<EquityRecommendationsPayload['historical_validation']>;
  readonly archiveSource?: string;
}

function fmtPct(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value)
    ? `${value >= 0 ? '+' : ''}${value.toFixed(2)}%`
    : 'Unavailable';
}

function fmtNum(value: number | null | undefined, digits = 2): string {
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : 'Unavailable';
}

export function ShadowValidationSummaryCard({
  validation,
  archiveSource,
}: ShadowValidationSummaryCardProps) {
  const dc = validation.decision_cohorts;
  const cohorts = dc?.cohorts;
  const buy = cohorts?.BUY;
  const watch = cohorts?.WATCH;
  const noTrade = cohorts?.NO_TRADE;
  const ps = validation.portfolio_simulation;
  const ov = validation.same_symbol_overlap;
  const prov = validation.archive_provenance;
  const ctx = validation.context_diagnostics;
  const scs = validation.sideways_counterfactual_shadow;

  const buyResolved = typeof buy?.resolved_signals === 'number' ? buy.resolved_signals : null;
  const buyTotal = typeof buy?.total_signals === 'number' ? buy.total_signals : null;
  const buyStatus = buy?.status ?? dc?.buy_history_status ?? 'UNAVAILABLE';
  const isBuyInsufficient = buyResolved === 0 || buyStatus === 'INSUFFICIENT_BUY_HISTORY';

  const regimes = ctx?.by_market_regime ? Object.keys(ctx.by_market_regime) : [];
  const signalDates =
    typeof watch?.unique_signal_dates === 'number'
      ? watch.unique_signal_dates
      : null;

  const watchNote =
    typeof watch?.avg_net_return_pct === 'number'
      ? watch.avg_net_return_pct < 0
        ? 'Historical WATCH trades had negative average returns in this sample.'
        : 'Historical WATCH trades had non-negative average returns in this sample.'
      : 'Historical WATCH return summary is unavailable.';

  const portfolioAvailable = ps?.status === 'AVAILABLE';

  return (
    <Card subtle className="space-y-3" aria-label="Shadow Validation Summary">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="space-y-0.5">
          <h4 className="text-xs font-bold text-text-primary">
            Shadow Validation Summary (Historical EOD Diagnostics)
          </h4>
          <p className="font-mono text-[11px] text-text-muted">
            Archive: {prov?.archive_source ?? archiveSource ?? 'Unavailable'} · Through:{' '}
            {prov?.latest_session ?? 'Unavailable'} · Historical simulated diagnostics only
          </p>
        </div>
        <Badge variant="neutral">Historical EOD</Badge>
      </div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {/* A. BUY Evidence */}
        <div className="space-y-1 rounded-lg border border-border bg-surface/50 p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-1.5">
            <span className="text-[11px] font-bold uppercase tracking-wide text-text-primary">
              BUY Evidence
            </span>
            <Badge variant={isBuyInsufficient ? 'warning' : 'neutral'}>{buyStatus}</Badge>
          </div>
          <p className="font-mono text-[11px] text-text-secondary">
            Signals: {buyTotal ?? 'Unavailable'} · Resolved: {buyResolved ?? 'Unavailable'}
          </p>
          <p className="text-xs text-text-secondary">
            {isBuyInsufficient
              ? 'BUY performance cannot yet be evaluated because no resolved historical BUY trades are available.'
              : `Resolved historical BUY trades: ${buyResolved}. Average net return: ${fmtPct(buy?.avg_net_return_pct)}.`}
          </p>
        </div>

        {/* B. Historical Decision Cohorts */}
        <div className="space-y-1 rounded-lg border border-border bg-surface/50 p-2.5">
          <span className="text-[11px] font-bold uppercase tracking-wide text-text-primary">
            Historical Decision Cohorts
          </span>
          <div className="space-y-0.5 font-mono text-[11px] text-text-secondary">
            <p>
              WATCH: {watch?.total_signals ?? 'Unavailable'} total (Resolved:{' '}
              {watch?.resolved_signals ?? 'Unavailable'}, Unres.:{' '}
              {watch?.unresolved_signals ?? 'Unavailable'}) · Avg net:{' '}
              {fmtPct(watch?.avg_net_return_pct)}
            </p>
            <p>
              NO_TRADE: {noTrade?.total_signals ?? 'Unavailable'} total (Resolved:{' '}
              {noTrade?.resolved_signals ?? 'Unavailable'}, Unres.:{' '}
              {noTrade?.unresolved_signals ?? 'Unavailable'}) · Avg net:{' '}
              {fmtPct(noTrade?.avg_net_return_pct)}
            </p>
          </div>
          <p className="text-xs text-text-secondary">{watchNote}</p>
        </div>

        {/* C. Portfolio Shadow Simulation */}
        <div className="space-y-1 rounded-lg border border-border bg-surface/50 p-2.5">
          <div className="flex flex-wrap items-center justify-between gap-1.5">
            <span className="text-[11px] font-bold uppercase tracking-wide text-text-primary">
              Portfolio Shadow Simulation
            </span>
            <Badge variant={portfolioAvailable ? 'info' : 'neutral'}>
              {ps?.status ?? 'UNAVAILABLE'}
            </Badge>
          </div>
          {portfolioAvailable ? (
            <div className="space-y-0.5 font-mono text-[11px] text-text-secondary">
              <p>
                Ending Equity Multiple: {fmtNum(ps?.ending_equity_multiple, 4)} · Max Drawdown:{' '}
                {typeof ps?.max_drawdown_pct === 'number'
                  ? `${ps.max_drawdown_pct.toFixed(2)}%`
                  : 'Unavailable'}
              </p>
              <p>
                Max Simultaneous Positions: {ps?.max_simultaneous_positions ?? 'Unavailable'} · Slot
                Limit: {ps?.position_slot_limit ?? 'Unconstrained equal-weight'}
              </p>
              <p className="text-[10px] text-text-muted">
                Method: {ps?.methodology ?? 'Unavailable'} · Capital:{' '}
                {ps?.capital_assumption ?? 'Unavailable'}
              </p>
            </div>
          ) : (
            <p className="text-xs text-text-secondary">
              Portfolio shadow simulation unavailable{ps?.reason ? ` (${ps.reason})` : ''}.
            </p>
          )}
          <p className="text-xs text-text-secondary">
            Portfolio results are simulated historical diagnostics, not actual account performance.
          </p>
        </div>

        {/* D. Data Quality */}
        <div className="space-y-1 rounded-lg border border-border bg-surface/50 p-2.5">
          <span className="text-[11px] font-bold uppercase tracking-wide text-text-primary">
            Data Quality & Coverage
          </span>
          <div className="space-y-0.5 font-mono text-[11px] text-text-secondary">
            <p>
              Sessions: {prov?.session_count ?? 'Unavailable'} · Signal Dates:{' '}
              {signalDates ?? 'Unavailable'}
            </p>
            <p>
              Market Regimes: {regimes.length > 0 ? regimes.join(', ') : 'Unavailable'}
            </p>
            <p>
              Unresolved / Missing: {validation.unresolved_or_excluded ?? 'Unavailable'} · Missing
              Marks: {ps?.missing_price_marks ?? 'Unavailable'}
            </p>
          </div>
          <p className="text-[11px] text-text-muted">
            Historical results do not guarantee future returns and never represent live performance.
          </p>
        </div>
      </div>

      {scs && (
        <div
          className="space-y-1 rounded-lg border border-warning/30 bg-warning/5 p-2.5"
          aria-label="SIDEWAYS Counterfactual Shadow"
        >
          <div className="flex flex-wrap items-center justify-between gap-1.5">
            <span className="text-[11px] font-bold uppercase tracking-wide text-text-primary">
              {scs.shadow_label ?? 'SIDEWAYS_COUNTERFACTUAL_SHADOW'}
            </span>
            <Badge variant="warning">
              {scs.disclaimer ?? 'SHADOW ONLY — NOT A LIVE BUY SIGNAL'}
            </Badge>
          </div>
          {scs.status === 'AVAILABLE' ? (
            <div className="space-y-0.5 font-mono text-[11px] text-text-secondary">
              <p>
                Evaluated: {scs.total_sideways_candidates_evaluated ?? 'Unavailable'} · Hypothetical:{' '}
                {scs.hypothetical_signals ?? 'Unavailable'} (Resolved:{' '}
                {scs.resolved_signals ?? 'Unavailable'}, Unres.:{' '}
                {scs.unresolved_signals ?? 'Unavailable'})
              </p>
              <p>
                Win Rate:{' '}
                {typeof scs.win_rate_pct === 'number' && Number.isFinite(scs.win_rate_pct)
                  ? `${scs.win_rate_pct.toFixed(2)}%`
                  : 'Unavailable'}{' '}
                · Avg Net: {fmtPct(scs.avg_net_return_pct)} · Median Net:{' '}
                {fmtPct(scs.median_net_return_pct)} · PF: {fmtNum(scs.profit_factor, 2)}
              </p>
            </div>
          ) : (
            <p className="text-xs text-text-secondary">
              Insufficient historical SIDEWAYS counterfactual observations ({scs.status ?? 'UNAVAILABLE'}).
            </p>
          )}
          <p className="text-[11px] text-text-muted">
            Separate hypothetical diagnostic evaluating legacy RANGE rules on SIDEWAYS candidates.
            Never counted in actual BUY, WATCH, or NO_TRADE cohorts.
          </p>
        </div>
      )}

      {ov && (
        <details className="rounded-lg border border-border bg-surface/30 px-3 py-2 text-[11px] text-text-secondary">
          <summary className="cursor-pointer font-semibold text-text-primary">
            Advanced Diagnostics (Overlap & Trade-Sequence Comparison)
          </summary>
          <div className="mt-1.5 space-y-1 font-mono text-[11px]">
            <p>
              Trade Windows: {ov.total_trade_windows ?? 'Unavailable'} · Unique Symbols:{' '}
              {ov.unique_symbols ?? 'Unavailable'} · Overlapping Pairs:{' '}
              {ov.overlapping_same_symbol_pairs_count ?? 'Unavailable'} · Max Concurrent Same
              Symbol: {ov.max_concurrent_same_symbol_windows ?? 'Unavailable'}
            </p>
            {ov.deduplicated_shadow_view && (
              <p>
                Deduplicated Shadow View: {ov.deduplicated_shadow_view.trade_count ?? 'Unavailable'}{' '}
                trades (dropped {ov.deduplicated_shadow_view.dropped_overlapping_count ?? 'Unavailable'}
                ) · Avg Net: {fmtPct(ov.deduplicated_shadow_view.avg_net_return_pct)}
              </p>
            )}
            {typeof ps?.baseline_comparison?.sequential_trade_max_drawdown_pct === 'number' && (
              <p className="text-text-muted">
                Sequential trade-compounding drawdown (trade-sequence statistic, NOT portfolio
                drawdown): {ps.baseline_comparison.sequential_trade_max_drawdown_pct.toFixed(2)}%
              </p>
            )}
          </div>
        </details>
      )}
    </Card>
  );
}
