import { useEffect } from 'react';
import { ErrorState, LoadingState, PageHeader, StatusIndicator } from '../../../components/shared';
import { Button, Card } from '../../../components/ui';
import { useAppStore } from '../../../stores/useAppStore';
import { useBrokerStore } from '../stores/useBrokerStore';
import { formatTimestamp } from '../utils/brokerPresentation';
import { BrokerCard } from './BrokerCard';
import { BrokerPreferencesPanel } from './BrokerPreferencesPanel';
import { BrokerSelectionCard } from './BrokerSelectionCard';
import { MarketDataStatusPanel } from './MarketDataStatusPanel';
import { OwnerAuthCard } from './OwnerAuthCard';
import { SymbolCoveragePanel } from './SymbolCoveragePanel';

export function BrokerConnectionsPanel() {
  const statusPayload = useBrokerStore((s) => s.statusPayload);
  const statusState = useBrokerStore((s) => s.statusState);
  const statusError = useBrokerStore((s) => s.statusError);
  const preferenceError = useBrokerStore((s) => s.preferenceError);
  const actionError = useBrokerStore((s) => s.actionError);
  const actionBusy = useBrokerStore((s) => s.actionBusy);
  const lastRefreshedUtc = useBrokerStore((s) => s.lastRefreshedUtc);
  const fetchBrokersStatus = useBrokerStore((s) => s.fetchBrokersStatus);
  const fetchSymbolCoverage = useBrokerStore((s) => s.fetchSymbolCoverage);
  const updateBrokerPreference = useBrokerStore((s) => s.updateBrokerPreference);
  const connectProvider = useBrokerStore((s) => s.connectProvider);
  const disconnectProvider = useBrokerStore((s) => s.disconnectProvider);
  const ownerAuthStatus = useAppStore((s) => s.ownerAuthStatus);

  useEffect(() => {
    const controller = new AbortController();
    void fetchBrokersStatus(controller.signal);
    return () => controller.abort();
  }, [fetchBrokersStatus]);

  const ownerAuthorized = ownerAuthStatus === 'authorized';

  return (
    <Card className="space-y-4">
      <PageHeader
        title="Broker Connections"
        subtitle="Explicit personal broker connection management across Angel One, Groww, and Zerodha. Page load and status refreshes never trigger broker authentication, external quote fetches, or order placement."
        badge={
          <StatusIndicator
            label={
              statusPayload?.order_execution_enabled === false
                ? 'Order Execution: DISABLED (Read-Only)'
                : 'Order Execution: CHECK'
            }
          />
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[11px] text-text-secondary">
              {lastRefreshedUtc ? `Last refreshed: ${formatTimestamp(lastRefreshedUtc)}` : 'Not refreshed yet'}
            </span>
            <Button
              variant="primary"
              size="sm"
              loading={statusState === 'loading'}
              onClick={() => {
                void fetchBrokersStatus();
                void fetchSymbolCoverage();
              }}
            >
              Refresh Status
            </Button>
          </div>
        }
      />

      {actionError && <ErrorState title="Broker action failed" message={actionError} />}

      {statusState === 'loading' && !statusPayload && (
        <LoadingState label="Loading broker status..." rows={4} />
      )}

      {statusState === 'error' && statusError && (
        <ErrorState
          title="Unable to load broker status"
          message={statusError}
          onRetry={() => void fetchBrokersStatus()}
        />
      )}

      {statusPayload && (
        <>
          <OwnerAuthCard />

          <BrokerSelectionCard
            payload={statusPayload}
            preferenceError={preferenceError}
            ownerAuthorized={ownerAuthorized}
            onSelectMarketDataBroker={(pid) => {
              if (!ownerAuthorized) return;
              void updateBrokerPreference('market_data', pid);
            }}
          />

          <MarketDataStatusPanel payload={statusPayload} />

          <SymbolCoveragePanel />

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            {statusPayload.providers.map((provider) => (
              <BrokerCard
                key={provider.provider_id}
                provider={provider}
                ownerAuthorized={ownerAuthorized}
                actionBusy={actionBusy}
                onConnect={(pid) => void connectProvider(pid)}
                onDisconnect={(pid) => void disconnectProvider(pid)}
              />
            ))}
          </div>

          <BrokerPreferencesPanel
            payload={statusPayload}
            onPreferenceChange={(purpose, pid) => void updateBrokerPreference(purpose, pid)}
          />
        </>
      )}
    </Card>
  );
}
