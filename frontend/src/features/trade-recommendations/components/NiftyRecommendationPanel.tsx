import { useState } from 'react';
import { EmptyState, StatusIndicator } from '../../../components/shared';
import { Button, Card } from '../../../components/ui';
import type { MarketDataRoutingStatus } from '../../../types';
import { DataFreshnessIndicator } from '../../brokers/components';
import { MarketSessionStatus } from '../../market-intelligence/components';
import type {
  NiftyRecommendationDetail,
  NiftyRecommendationsPayload,
} from '../types/recommendations';
import { RecommendationDecisionBadge } from './RecommendationDecisionBadge';

export interface NiftyRecommendationPanelProps {
  readonly payload: NiftyRecommendationsPayload | null;
  readonly routingStatus: MarketDataRoutingStatus | null;
}

type HorizonView = 'ALL' | 'INTRADAY' | 'SWING';

function NiftyHorizonCard({ rec }: { readonly rec: NiftyRecommendationDetail }) {
  const [showTech, setShowTech] = useState(false);
  const isIntraday = String(rec.horizon).toUpperCase() === 'INTRADAY';
  const freshness = rec.data_freshness ?? 'UNAVAILABLE';
  const isLiveFresh = freshness === 'LIVE' || freshness === 'FRESH';

  return (
    <Card subtle className="space-y-3" aria-label={`NIFTY ${rec.horizon} Recommendation`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="text-sm font-bold text-text-primary">
              NIFTY 50 — {isIntraday ? 'Intraday' : 'Swing (Historical EOD)'}
            </h4>
            <RecommendationDecisionBadge decision={rec.decision} />
            <DataFreshnessIndicator freshness={freshness} />
          </div>
          <p className="font-mono text-[11px] text-text-secondary">
            Provenance: {rec.source_provenance ?? '--'} · Latest: {rec.latest_timestamp ?? '--'} · Closed bars:{' '}
            {rec.closed_candles_used ?? '--'} · Regime: {rec.market_regime ?? '--'}
          </p>
        </div>

        {isIntraday && !isLiveFresh && (
          <StatusIndicator label="LIVE GATE INACTIVE" variant="warning" />
        )}
      </div>

      {rec.qualification_explanation && (
        <p className="text-xs text-text-primary">{rec.qualification_explanation}</p>
      )}

      <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
        <div className="rounded-lg border border-border bg-surface/60 p-2.5 text-xs">
          <div className="font-semibold text-text-primary">Entry Condition</div>
          <p className="mt-0.5 text-text-secondary">
            {rec.entry_condition ?? 'Unavailable'}
          </p>
        </div>
        <div className="rounded-lg border border-border bg-surface/60 p-2.5 text-xs">
          <div className="font-semibold text-text-primary">Invalidation Condition</div>
          <p className="mt-0.5 text-text-secondary">
            {rec.invalidation_condition ?? 'Unavailable'}
          </p>
        </div>
      </div>

      {rec.structural_levels && (
        <div className="flex flex-wrap gap-x-4 gap-y-1 font-mono text-[11px] text-text-secondary">
          <span>Support: {rec.structural_levels.support ?? 'Unavailable'}</span>
          <span>Pivot: {rec.structural_levels.pivot ?? 'Unavailable'}</span>
          <span>Resistance: {rec.structural_levels.resistance ?? 'Unavailable'}</span>
        </div>
      )}

      {(rec.missing_evidence?.length || rec.known_limitations?.length) ? (
        <div className="space-y-1 rounded-lg border border-warning/30 bg-warning/5 p-2.5 text-[11px] text-warning">
          {rec.missing_evidence && rec.missing_evidence.length > 0 && (
            <div>
              <b>Missing evidence:</b> {rec.missing_evidence.join(' · ')}
            </div>
          )}
          {rec.known_limitations && rec.known_limitations.length > 0 && (
            <ul className="list-disc space-y-0.5 pl-4">
              {rec.known_limitations.map((lim, i) => (
                <li key={i}>{lim}</li>
              ))}
            </ul>
          )}
        </div>
      ) : null}

      <div>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => setShowTech((prev) => !prev)}
        >
          {showTech ? 'Hide Technical Details' : 'Show Technical Details'}
        </Button>

        {showTech && (
          <div className="mt-2 space-y-2 rounded-lg border border-border bg-surface/60 p-3 text-xs text-text-secondary">
            {rec.multi_timeframe?.explanation && (
              <p>
                <b>Multi-timeframe:</b> {rec.multi_timeframe.explanation}
              </p>
            )}
            {rec.volume_participation?.detail && (
              <p>
                <b>Volume:</b> {rec.volume_participation.detail}
              </p>
            )}
            {rec.technical_reasons && rec.technical_reasons.length > 0 && (
              <ul className="list-disc space-y-0.5 pl-4">
                {rec.technical_reasons.map((r, i) => (
                  <li key={i}>{r}</li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}

export function NiftyRecommendationPanel({
  payload,
  routingStatus,
}: NiftyRecommendationPanelProps) {
  const [horizon, setHorizon] = useState<HorizonView>('ALL');

  if (!payload) {
    return (
      <Card subtle>
        <EmptyState
          title="NIFTY recommendations unavailable"
          description="No NIFTY recommendation payload was returned by the backend."
        />
      </Card>
    );
  }

  const recs = payload.recommendations.filter((r) =>
    horizon === 'ALL' ? true : String(r.horizon).toUpperCase() === horizon,
  );

  return (
    <div className="space-y-3" aria-label="NIFTY Intraday and Swing Recommendations">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="space-y-0.5">
          <h3 className="text-sm font-bold text-text-primary">NIFTY 50 Recommendations (Intraday &amp; Swing)</h3>
          <p className="text-[11px] text-text-secondary">
            Intraday requires active live market data; Swing uses completed Historical EOD sessions.
          </p>
        </div>
        <div className="inline-flex items-center gap-1 rounded-lg border border-border bg-surface-subtle p-0.5">
          {(['ALL', 'INTRADAY', 'SWING'] as const).map((h) => (
            <Button
              key={h}
              variant={horizon === h ? 'primary' : 'ghost'}
              size="sm"
              onClick={() => setHorizon(h)}
            >
              {h === 'ALL' ? 'All Horizons' : h === 'INTRADAY' ? 'Intraday' : 'Swing'}
            </Button>
          ))}
        </div>
      </div>

      <MarketSessionStatus
        marketSession={routingStatus?.market_session}
        exchangeSessionDate={routingStatus?.exchange_session_date}
      />

      {recs.length === 0 ? (
        <EmptyState
          title="No NIFTY recommendations for selected horizon"
          description="Switch horizon filter to inspect available Intraday or Swing evaluations."
        />
      ) : (
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
          {recs.map((rec) => (
            <NiftyHorizonCard key={rec.horizon} rec={rec} />
          ))}
        </div>
      )}
    </div>
  );
}
