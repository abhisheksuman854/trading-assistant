import { DataTable, StatusIndicator, type DataTableColumn } from '../../../components/shared';
import { Badge, Button, type BadgeVariant } from '../../../components/ui';
import type { SymbolCoverageItem } from '../../../types';
import { formatTimestamp } from '../utils/brokerPresentation';
import { DataFreshnessIndicator } from './DataFreshnessIndicator';
import { SubscriptionStatusIndicator } from './SubscriptionStatusIndicator';

export interface SymbolCoverageTableProps {
  readonly rows: readonly SymbolCoverageItem[];
  readonly busy: boolean;
  readonly ownerAuthorized: boolean;
  readonly onUnsubscribe: (symbol: string, exchange?: string) => Promise<unknown>;
}

function coverageBadgeVariant(state: string): BadgeVariant {
  const s = state.toUpperCase();
  if (s === 'LIVE_DATA_READY') return 'success';
  if (s === 'WAITING_FOR_FIRST_TICK' || s === 'SYMBOL_NOT_SUBSCRIBED') return 'info';
  if (s === 'LIVE_DATA_STALE' || s === 'AUTHENTICATION_REQUIRED') return 'warning';
  if (s === 'SYMBOL_NOT_SUPPORTED') return 'danger';
  return 'neutral';
}

export function SymbolCoverageTable({
  rows,
  busy,
  ownerAuthorized,
  onUnsubscribe,
}: SymbolCoverageTableProps) {
  const columns: readonly DataTableColumn<SymbolCoverageItem>[] = [
    {
      key: 'symbol',
      header: 'Symbol',
      render: (row) => (
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="font-mono text-xs font-semibold text-text-primary">{row.symbol}</span>
          <Badge variant="neutral">{row.exchange}</Badge>
          {!row.token_mapping_valid && <Badge variant="warning">No token</Badge>}
        </div>
      ),
    },
    {
      key: 'coverage',
      header: 'Coverage',
      render: (row) => (
        <StatusIndicator
          label={row.coverage_state}
          variant={coverageBadgeVariant(row.coverage_state)}
        />
      ),
    },
    {
      key: 'freshness',
      header: 'Freshness',
      render: (row) => (
        <DataFreshnessIndicator
          freshness={row.observation_freshness}
          ageSeconds={row.age_seconds}
        />
      ),
    },
    {
      key: 'last_tick',
      header: 'Last Tick',
      render: (row) => (
        <span className="font-mono text-[11px] text-text-secondary">
          {formatTimestamp(row.last_observation_timestamp, '--')}
        </span>
      ),
    },
    {
      key: 'reason',
      header: 'Reason / Source',
      render: (row) => {
        const reason = row.unavailable_reason ?? (row.live_ready ? 'Fresh live tick' : '--');
        return (
          <div className="space-y-0.5 text-[11px] text-text-secondary">
            <div>{reason}</div>
            {!row.live_ready && row.historical_eod_session && (
              <div className="font-mono text-[10px] text-warning">
                Historical EOD fallback: {row.historical_eod_session}
              </div>
            )}
          </div>
        );
      },
    },
    {
      key: 'subscription',
      header: 'Subscription',
      align: 'right',
      render: (row) => {
        const subState = row.subscription_lifecycle_state ?? row.subscription_status ?? 'NOT_REQUESTED';
        const canUnsub = row.user_requested === true;
        return (
          <div className="inline-flex items-center justify-end gap-1.5">
            <SubscriptionStatusIndicator state={subState} />
            {canUnsub && (
              <Button
                variant="danger"
                size="sm"
                disabled={busy || !ownerAuthorized}
                onClick={() => void onUnsubscribe(row.symbol, row.exchange)}
              >
                Unsubscribe
              </Button>
            )}
          </div>
        );
      },
    },
  ];

  return (
    <DataTable
      columns={columns}
      rows={rows}
      rowKey={(row) => `${row.exchange}:${row.symbol}`}
      emptyTitle="No matching symbols"
      emptyDescription="Adjust your filter or enter NSE symbols above to check coverage."
    />
  );
}
