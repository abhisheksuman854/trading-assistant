import { Badge, Button, Card } from '../../../components/ui';
import type { BrokerProviderStatus } from '../../../types';
import {
  CORE_CAPABILITY_ROWS,
  capabilityBadgeVariant,
  deriveAuthBadge,
  deriveDataBadge,
  derivePortfolioBadge,
  deriveProviderActionState,
  formatTimestamp,
} from '../utils/brokerPresentation';

export interface BrokerCardProps {
  readonly provider: BrokerProviderStatus;
  readonly ownerAuthorized: boolean;
  readonly actionBusy: boolean;
  readonly onConnect: (providerId: string) => void;
  readonly onDisconnect: (providerId: string) => void;
}

export function BrokerCard({
  provider,
  ownerAuthorized,
  actionBusy,
  onConnect,
  onDisconnect,
}: BrokerCardProps) {
  const authBadge = deriveAuthBadge(provider);
  const dataBadge = deriveDataBadge(provider);
  const portfolioBadge = derivePortfolioBadge(provider);
  const action = deriveProviderActionState(provider);
  const diag = provider.diagnostics ?? {};

  return (
    <Card className="flex min-w-0 flex-col justify-between space-y-3">
      <div className="space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0">
            <h3 className="text-sm font-bold text-text-primary">{provider.display_name}</h3>
            <p className="font-mono text-[11px] text-text-secondary">{provider.provider_id}</p>
          </div>
          <Badge variant="neutral">READ-ONLY</Badge>
        </div>

        <div className="grid grid-cols-2 gap-2 text-xs">
          <div className="min-w-0 space-y-1 rounded-lg border border-border bg-surface-subtle p-2.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-text-secondary">
              Authentication
            </div>
            <Badge variant={authBadge.variant} className="max-w-full break-all">
              {authBadge.label}
            </Badge>
          </div>
          <div className="min-w-0 space-y-1 rounded-lg border border-border bg-surface-subtle p-2.5">
            <div className="text-[10px] font-semibold uppercase tracking-wider text-text-secondary">
              Data Connection
            </div>
            <Badge variant={dataBadge.variant} className="max-w-full break-all">
              {dataBadge.label}
            </Badge>
          </div>
        </div>

        <div className="space-y-1.5 rounded-lg border border-border bg-surface-subtle p-2.5 text-xs">
          <div className="flex items-center justify-between gap-2">
            <span className="text-text-secondary">Last Successful Auth</span>
            <span className="font-mono text-[11px] text-text-primary">
              {formatTimestamp(provider.last_authenticated_at, 'None in current runtime')}
            </span>
          </div>
          <div className="flex items-center justify-between gap-2">
            <span className="text-text-secondary">Last Data Time</span>
            <span className="font-mono text-[11px] text-text-primary">
              {formatTimestamp(provider.last_known_data_timestamp)}
            </span>
          </div>
          <div className="flex items-center justify-between gap-2">
            <span className="text-text-secondary">Portfolio API</span>
            <Badge variant={portfolioBadge.variant}>{portfolioBadge.label}</Badge>
          </div>
          {typeof diag.freshness_status === 'string' && (
            <div className="flex items-center justify-between gap-2">
              <span className="text-text-secondary">Data Freshness</span>
              <Badge variant={diag.freshness_status === 'FRESH' ? 'success' : 'neutral'}>
                {diag.freshness_status}
              </Badge>
            </div>
          )}
        </div>

        <div className="space-y-1.5">
          <div className="text-[10px] font-semibold uppercase tracking-wider text-text-secondary">
            Core Capabilities
          </div>
          <div className="space-y-1">
            {CORE_CAPABILITY_ROWS.map(([key, label]) => (
              <div key={key} className="flex items-center justify-between text-xs">
                <span className="text-text-secondary">{label}</span>
                <Badge variant={capabilityBadgeVariant(provider.capabilities?.[key])}>
                  {provider.capabilities?.[key] ?? 'NOT_VERIFIED'}
                </Badge>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border pt-2.5">
        {action.canDisconnect && (
          <Button
            variant="danger"
            size="sm"
            disabled={!ownerAuthorized || actionBusy}
            title={ownerAuthorized ? action.disconnectReason : 'Unlock TradeLens Owner Auth first.'}
            onClick={() => onDisconnect(provider.provider_id)}
          >
            {action.disconnectLabel}
          </Button>
        )}
        {!action.canDisconnect && (
          <Button
            variant="primary"
            size="sm"
            disabled={!action.canConnect || !ownerAuthorized || actionBusy}
            title={ownerAuthorized ? action.connectReason : 'Unlock TradeLens Owner Auth first.'}
            onClick={() => onConnect(provider.provider_id)}
          >
            {action.connectLabel}
          </Button>
        )}
      </div>
    </Card>
  );
}
