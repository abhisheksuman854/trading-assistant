import { Badge, Card } from '../../../components/ui';
import { DataFreshnessIndicator } from '../../brokers/components';
import type { BuyReadinessFunnelPayload } from '../types/recommendations';

export interface BuyReadinessFunnelCardProps {
  readonly funnel: BuyReadinessFunnelPayload;
}

export function BuyReadinessFunnelCard({ funnel }: BuyReadinessFunnelCardProps) {
  const stages = funnel.stages ?? [];
  const ov = funnel.overlapping_secondary_diagnostics;
  const rec = funnel.reconciliation_check;
  const universe = funnel.universe_count ?? 0;
  const isUnavail = funnel.status === 'UNAVAILABLE' || universe === 0;
  const isBuyOpen = funnel.market_gate_open === true;

  return (
    <Card subtle className="space-y-3" aria-label="BUY Opportunity Readiness Funnel">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="text-xs font-bold text-text-primary">
              BUY Opportunity Readiness Funnel
            </h4>
            <Badge variant={isUnavail ? 'neutral' : isBuyOpen ? 'success' : 'warning'}>
              {isUnavail
                ? 'UNAVAILABLE'
                : isBuyOpen
                  ? 'Market Gate: OPEN (UPTREND)'
                  : `Market Gate: BLOCKED (${funnel.market_regime ?? 'UNAVAILABLE'})`}
            </Badge>
          </div>
          <p className="font-mono text-[11px] text-text-muted">
            Source: {funnel.data_source ?? 'PUBLIC_NSE_EOD'} · Session:{' '}
            {funnel.session_date ?? 'Unavailable'}
          </p>
        </div>
        <DataFreshnessIndicator freshness={funnel.data_freshness ?? 'HISTORICAL_EOD'} />
      </div>

      {/* Primary answer to "Why are there no BUY opportunities?" */}
      <div className="rounded-lg border border-info/30 bg-info/5 px-3 py-2 text-xs text-text-primary">
        <p className="font-semibold">
          {funnel.status === 'BUY_AVAILABLE'
            ? 'BUY Eligibility Summary'
            : 'Why are there no BUY opportunities?'}
        </p>
        <p className="mt-0.5 text-text-secondary">
          {funnel.primary_explanation ?? 'BUY readiness explanation is currently unavailable.'}
        </p>
      </div>

      {isUnavail ? (
        <p className="text-xs text-text-secondary">
          Funnel stages are unavailable until verified NSE EOD data is loaded.
        </p>
      ) : (
        <div className="space-y-2">
          {stages.map((stage) => {
            const pct =
              stage.denominator > 0
                ? Math.min(100, Math.round((stage.passed_count / stage.denominator) * 100))
                : 0;
            const barColor =
              stage.scope === 'MARKET_WIDE'
                ? stage.passed_count > 0
                  ? 'bg-success'
                  : 'bg-warning'
                : 'bg-info';
            return (
              <div
                key={stage.stage_id}
                className="space-y-1 rounded-lg border border-border bg-surface/50 px-3 py-2"
              >
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-semibold text-text-primary">{stage.label}</span>
                    <Badge variant="neutral">{stage.scope.replace('_', ' ')}</Badge>
                  </div>
                  <span className="font-mono text-[11px] text-text-primary">
                    {stage.passed_count} / {stage.denominator}
                  </span>
                </div>

                <div className="h-1.5 w-full overflow-hidden rounded-full bg-border/60">
                  <div className={`h-full ${barColor}`} style={{ width: `${pct}%` }} />
                </div>

                <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-0.5 text-[11px] text-text-secondary">
                  <span>{stage.explanation}</span>
                  <span className="font-mono text-[10px] text-text-muted">
                    {stage.blocked_count > 0 ? `Blocked: ${stage.blocked_count}` : null}
                    {stage.blocked_count > 0 && stage.missing_or_insufficient_count > 0 ? ' · ' : null}
                    {stage.missing_or_insufficient_count > 0
                      ? `Missing/Insuff.: ${stage.missing_or_insufficient_count}`
                      : null}
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {!isUnavail && (
        <details className="rounded-lg border border-border bg-surface/30 px-3 py-2 text-[11px] text-text-secondary">
          <summary className="cursor-pointer font-semibold text-text-primary">
            Advanced Details (Reason Codes & Overlapping Diagnostics)
          </summary>
          <div className="mt-1.5 space-y-1 font-mono text-[11px]">
            <p>
              Primary Reason Code: {funnel.primary_reason_code ?? 'UNAVAILABLE'} · Stock BUY-Ready:{' '}
              {funnel.stock_buy_ready_count ?? 'Unavailable'} · Final BUY:{' '}
              {funnel.final_buy_count ?? 'Unavailable'}
            </p>
            {rec && (
              <p>
                Reconciliation: {rec.mutually_exclusive_sum ?? '--'} / {rec.universe_count ?? '--'}{' '}
                ({rec.is_reconciled ? 'RECONCILED' : 'CHECK_REQUIRED'})
              </p>
            )}
            {ov && (
              <div className="pt-1 text-text-muted">
                <p className="font-semibold text-text-secondary">
                  Overlapping Secondary Diagnostics (do not sum):
                </p>
                <p>
                  Missing Volume: {ov.missing_volume_evidence ?? 0} · Missing Delivery:{' '}
                  {ov.missing_delivery_evidence ?? 0} · RS 20D &le; 0%:{' '}
                  {ov.non_positive_rs_20d ?? 0} · Vol &lt; 1.2x: {ov.volume_below_1_2x ?? 0} ·
                  Counter-Trend Breakouts: {ov.counter_trend_confirmed_breakouts ?? 0}
                </p>
              </div>
            )}
          </div>
        </details>
      )}
    </Card>
  );
}
