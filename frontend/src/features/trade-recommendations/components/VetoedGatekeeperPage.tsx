import { EmptyState, ErrorState, LoadingState, MetricCard, PageHeader, StatusIndicator } from '../../../components/shared';
import { Button, Card } from '../../../components/ui';
import { DataFreshnessIndicator } from '../../brokers/components';
import { useVetoedGatekeeper } from '../hooks/useVetoedGatekeeper';
import type { ScanVetoItem } from '../types/recommendations';
import { RecommendationDecisionBadge } from './RecommendationDecisionBadge';

export function VetoedGatekeeperPage() {
  const { scanData, equityData, niftyData, loadState, error, refresh } = useVetoedGatekeeper();

  const scanVetoed: readonly ScanVetoItem[] = (scanData?.avoid_or_vetoed ?? []).map((raw) => ({
    symbol: String(raw.symbol ?? 'UNKNOWN'),
    name: typeof raw.name === 'string' ? raw.name : null,
    veto_reasons: Array.isArray(raw.veto_reasons)
      ? raw.veto_reasons.map((r) => String(r))
      : undefined,
    decision: typeof raw.decision === 'string' ? raw.decision : undefined,
  }));
  const rejectedEquities = equityData?.rejected_samples ?? [];
  const niftyIntraday = niftyData?.recommendations.find(
    (r) => String(r.horizon).toUpperCase() === 'INTRADAY',
  );
  const intradayBlocked = niftyData ? !niftyData.intraday_suitable : false;

  return (
    <Card className="space-y-4">
      <PageHeader
        title="Vetoed Gatekeeper"
        subtitle="Explains why TradeLens blocked, rejected, or held back trades due to regime, risk, or data-readiness gates."
        badge={
          <StatusIndicator
            label={`${scanVetoed.length + rejectedEquities.length} Blocked / Rejected`}
            variant="warning"
          />
        }
        actions={
          <Button
            variant="primary"
            size="sm"
            loading={loadState === 'loading'}
            onClick={() => void refresh()}
          >
            Refresh Gatekeeper
          </Button>
        }
      />

      {loadState === 'loading' && !scanData && !equityData && (
        <LoadingState label="Loading Gatekeeper veto evaluations..." rows={4} />
      )}

      {loadState === 'error' && error && (
        <ErrorState
          title="Unable to load Vetoed Gatekeeper"
          message={error}
          onRetry={() => void refresh()}
        />
      )}

      {(scanData || equityData || niftyData) && (
        <div className="space-y-4">
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
            <MetricCard
              label="Watchlist / Scan Vetoed"
              value={scanVetoed.length}
              detail="From /api/scan avoid_or_vetoed"
            />
            <MetricCard
              label="NSE Equity Rejected (NO_TRADE)"
              value={equityData?.decision_counts?.NO_TRADE ?? rejectedEquities.length}
              detail={`Sampled: ${rejectedEquities.length} · Source: ${equityData?.data_source ?? 'PUBLIC_NSE_EOD'}`}
            />
            <MetricCard
              label="NIFTY Intraday Gate"
              value={intradayBlocked ? 'BLOCKED' : niftyData ? 'OPEN' : 'UNAVAILABLE'}
              detail={niftyIntraday?.qualification_explanation ?? 'Requires live NSE data'}
            />
          </div>

          {(equityData?.no_actionable_reason || (intradayBlocked && niftyIntraday)) && (
            <Card subtle className="space-y-2 border-warning/30" aria-label="System-Level Gates">
              <h3 className="text-xs font-bold text-text-primary">Market-Regime &amp; Readiness Gates</h3>
              {equityData?.no_actionable_reason && (
                <p className="text-xs text-warning">
                  <b>Regime Gate:</b> {equityData.no_actionable_reason}
                </p>
              )}
              {intradayBlocked && niftyIntraday && (
                <div className="space-y-1 text-xs text-text-secondary">
                  <p className="text-warning">
                    <b>Intraday Readiness Gate:</b> {niftyIntraday.qualification_explanation}
                  </p>
                  {niftyIntraday.missing_evidence && niftyIntraday.missing_evidence.length > 0 && (
                    <p className="font-mono text-[11px]">
                      Missing evidence: {niftyIntraday.missing_evidence.join(' · ')}
                    </p>
                  )}
                </div>
              )}
            </Card>
          )}

          <div className="space-y-2" aria-label="Scan Vetoed Setups">
            <h3 className="text-sm font-bold text-text-primary">Live / Watchlist Vetoed Setups</h3>
            {scanVetoed.length === 0 ? (
              <Card subtle>
                <EmptyState
                  title="No live/watchlist setups vetoed"
                  description="No symbols were flagged in /api/scan avoid_or_vetoed. Rejected NSE EOD setups are listed below."
                />
              </Card>
            ) : (
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2 lg:grid-cols-3">
                {scanVetoed.map((v) => (
                  <Card key={v.symbol} subtle className="space-y-2 border-danger/30">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-sm font-bold text-text-primary">{v.symbol}</span>
                      <RecommendationDecisionBadge decision="VETOED" />
                    </div>
                    {v.name && <p className="text-xs text-text-secondary">{v.name}</p>}
                    <ul className="list-disc space-y-1 pl-4 text-xs text-danger">
                      {(v.veto_reasons ?? ['Blocked by Gatekeeper rules.']).map((r, i) => (
                        <li key={i}>{r}</li>
                      ))}
                    </ul>
                  </Card>
                ))}
              </div>
            )}
          </div>

          <div className="space-y-2" aria-label="Rejected NSE Equity Setups">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-bold text-text-primary">
                Blocked / Rejected NSE Equity Setups (NO_TRADE)
              </h3>
              <DataFreshnessIndicator freshness={equityData?.data_freshness ?? 'HISTORICAL_EOD'} />
            </div>

            {rejectedEquities.length === 0 ? (
              <Card subtle>
                <EmptyState
                  title="No rejected equity samples returned"
                  description="No NO_TRADE equity samples were present in the current response."
                />
              </Card>
            ) : (
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                {rejectedEquities.map((item) => {
                  const blocking = item.decision_timing?.swing?.blocking_conditions ?? [];
                  const reasons = item.rejection_reasons ?? [];
                  const flags = item.risk_flags ?? [];
                  const missing = item.missing_evidence ?? [];
                  return (
                    <Card key={item.symbol} subtle className="space-y-2 border-warning/30">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <span className="font-mono text-sm font-bold text-text-primary">{item.symbol}</span>
                          {item.opportunity_ranking?.priority_group && (
                            <span className="font-mono text-[10px] text-text-secondary">
                              {item.opportunity_ranking.priority_group}
                            </span>
                          )}
                        </div>
                        <RecommendationDecisionBadge decision={item.decision} />
                      </div>

                      {item.explanation && (
                        <p className="text-xs text-text-primary">{item.explanation}</p>
                      )}

                      <div className="space-y-1 text-xs text-text-secondary">
                        {reasons.map((r, i) => (
                          <p key={`r-${i}`} className="text-danger">• Rejection: {r}</p>
                        ))}
                        {blocking.map((b, i) => (
                          <p key={`b-${i}`} className="text-warning">• Blocking condition: {b}</p>
                        ))}
                        {flags.length > 0 && <p>• Risk flags: {flags.join(', ')}</p>}
                        {missing.length > 0 && (
                          <p className="font-mono text-[11px]">• Missing evidence: {missing.join(', ')}</p>
                        )}
                      </div>
                    </Card>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      )}
    </Card>
  );
}
