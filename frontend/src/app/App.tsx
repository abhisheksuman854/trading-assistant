import { ALL_NAV_ITEMS } from './config/navigation';
import { AppLayout } from '../components/layout';
import { EmptyState, PageHeader, StatusIndicator } from '../components/shared';
import { Card } from '../components/ui';
import { BrokerConnectionsPanel } from '../features/brokers/components';
import { MarketIntelligencePage } from '../features/market-intelligence/components';
import { OpportunityScannerPage } from '../features/opportunity-scanner/components';
import {
  TopShortlistedTradesPage,
  VetoedGatekeeperPage,
} from '../features/trade-recommendations/components';
import { useUserPreferencesStore } from '../stores/useUserPreferencesStore';
import { useWorkspaceStore } from '../stores/useWorkspaceStore';

export function App() {
  const activeTab = useWorkspaceStore((s) => s.activeTab);
  const activeWorkspace = useWorkspaceStore((s) => s.activeWorkspace);
  const uxMode = useUserPreferencesStore((s) => s.uxMode);
  const currentItem = ALL_NAV_ITEMS.find((item) => item.id === activeTab) ?? ALL_NAV_ITEMS[0];

  return (
    <AppLayout>
      {activeTab === 'brokers' ? (
        <BrokerConnectionsPanel />
      ) : activeTab === 'intelligence' ? (
        <MarketIntelligencePage />
      ) : activeTab === 'scanner' ? (
        <OpportunityScannerPage />
      ) : activeTab === 'shortlist' ? (
        <TopShortlistedTradesPage />
      ) : activeTab === 'vetoed' ? (
        <VetoedGatekeeperPage />
      ) : (
        <Card className="space-y-4">
          <PageHeader
            title={currentItem?.label ?? 'Market Intelligence'}
            subtitle={`Workspace: ${activeWorkspace} · Mode: ${uxMode}`}
            badge={<StatusIndicator label="SHELL MIGRATED (CHUNK 4)" variant="info" />}
          />
          <EmptyState
            title={`${currentItem?.label ?? 'Workspace'} feature migration pending (Chunk 5)`}
            description="Application shell and navigation are active in React. Existing production features remain available in the Legacy UI without modification."
            action={
              <a
                href="http://127.0.0.1:8080/"
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center rounded-md border border-border-strong bg-surface px-3 py-1.5 text-xs font-semibold text-text-primary hover:bg-surface-hover"
              >
                Open Legacy Dashboard (:8080)
              </a>
            }
          />
        </Card>
      )}
    </AppLayout>
  );
}
