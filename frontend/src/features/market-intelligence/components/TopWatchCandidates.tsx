import { EmptyState, StatusIndicator } from '../../../components/shared';
import { Button, Card } from '../../../components/ui';
import { useWorkspaceStore } from '../../../stores/useWorkspaceStore';
import type { EquityRecommendationItem, EquityRecommendationsResponse } from '../../../types';
import { DataFreshnessIndicator } from '../../brokers/components';

export interface TopWatchCandidatesProps {
  readonly data: EquityRecommendationsResponse | null;
  readonly error: string | null;
}

function formatPrice(val: number | null | undefined): string {
  return typeof val === 'number' && Number.isFinite(val)
    ? `₹${val.toLocaleString('en-IN', { maximumFractionDigits: 2 })}`
    : 'Unavailable';
}

function formatPct(val: number | null | undefined): string {
  if (typeof val !== 'number' || !Number.isFinite(val)) return '';
  const sign = val >= 0 ? '+' : '';
  return ` (${sign}${val.toFixed(2)}%)`;
}

function CandidateRow({
  item,
  badgeLabel,
  badgeVariant,
}: {
  readonly item: EquityRecommendationItem;
  readonly badgeLabel: string;
  readonly badgeVariant: 'info' | 'warning';
}) {
  const missing = item.missing_evidence ?? [];
  return (
    <div className="rounded-lg border border-border bg-surface/60 p-3 space-y-1.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-mono text-sm font-bold text-text-primary">{item.symbol}</span>
          <StatusIndicator label={badgeLabel} variant={badgeVariant} />
        </div>
        <span className="font-mono text-xs text-text-primary">
          {formatPrice(item.last_eod_close)}
          {formatPct(item.daily_change_pct)}
        </span>
      </div>

      {item.explanation && <p className="text-xs text-text-secondary">{item.explanation}</p>}

      <div className="space-y-0.5 text-[11px] text-text-secondary">
        {item.entry_condition && (
          <p>
            <b className="text-text-primary">Entry / Upgrade condition:</b> {item.entry_condition}
          </p>
        )}
        {item.invalidation_condition && (
          <p>
            <b className="text-text-primary">Invalidation:</b> {item.invalidation_condition}
          </p>
        )}
        {missing.length > 0 && (
          <p className="font-mono text-warning">
            <b>Missing evidence:</b> {missing.join(', ')}
          </p>
        )}
      </div>
    </div>
  );
}

export function TopWatchCandidates({ data, error }: TopWatchCandidatesProps) {
  const setActiveTab = useWorkspaceStore((s) => s.setActiveTab);

  if (error || !data || data.status === 'UNAVAILABLE') {
    return (
      <Card subtle className="space-y-2" aria-label="Top Opportunities Preview">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-bold text-text-primary">Top Opportunities Preview</h3>
          <DataFreshnessIndicator freshness="UNAVAILABLE" />
        </div>
        <EmptyState
          title="Opportunities unavailable"
          description="No verified BUY or WATCH candidates could be loaded from the recommendation endpoint."
        />
      </Card>
    );
  }

  const buyCount = data.decision_counts?.BUY ?? data.buy_candidates?.length ?? 0;
  const buyList = (data.buy_candidates ?? []).filter((c) => c.decision === 'BUY').slice(0, 5);
  // Preserve exact backend ranking/order and strictly filter to actual WATCH decision only.
  const watchList = (data.watch_candidates ?? []).filter((c) => c.decision === 'WATCH').slice(0, 5);
  const freshness = data.data_freshness ?? 'HISTORICAL_EOD';
  const sessionDate = data.session_date ?? '--';
  const archive = data.archive_source ?? '--';

  return (
    <Card subtle className="space-y-3" aria-label="Top Opportunities Preview">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="space-y-0.5">
          <h3 className="text-sm font-bold text-text-primary">
            {buyCount === 0 && watchList.length > 0
              ? 'WATCHLIST — NOT BUY RECOMMENDATIONS'
              : 'Top Opportunities Preview'}
          </h3>
          <p className="font-mono text-[11px] text-text-secondary">
            PUBLIC_NSE_EOD ({archive}) · Session: {sessionDate} · Ranked by backend order
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <DataFreshnessIndicator freshness={freshness} />
          <Button variant="secondary" size="sm" onClick={() => setActiveTab('scanner')}>
            Open Opportunity Scanner
          </Button>
        </div>
      </div>

      {buyList.length > 0 && (
        <div className="space-y-2" aria-label="BUY Candidates">
          <p className="text-xs font-semibold text-text-primary">BUY Candidates</p>
          {buyList.map((item) => (
            <CandidateRow key={item.symbol} item={item} badgeLabel="BUY" badgeVariant="info" />
          ))}
        </div>
      )}

      {watchList.length === 0 && buyList.length === 0 ? (
        <EmptyState
          title="No WATCH or BUY candidates available"
          description="No equities qualified as BUY or WATCH in the evaluated session."
        />
      ) : (
        watchList.length > 0 && (
          <div className="space-y-2" aria-label="WATCH Candidates">
            {buyList.length > 0 && (
              <p className="text-xs font-semibold text-text-primary">
                WATCHLIST — NOT BUY RECOMMENDATIONS
              </p>
            )}
            {watchList.map((item) => (
              <CandidateRow key={item.symbol} item={item} badgeLabel="WATCH" badgeVariant="warning" />
            ))}
          </div>
        )
      )}
    </Card>
  );
}
