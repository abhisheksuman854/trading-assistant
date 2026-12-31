import type { BadgeVariant } from '../../../components/ui';
import type { BrokerProviderStatus } from '../../../types';

export interface BadgeDescriptor {
  readonly label: string;
  readonly variant: BadgeVariant;
}

export interface ProviderActionInfo {
  readonly canConnect: boolean;
  readonly connectLabel: string;
  readonly connectReason: string;
  readonly canDisconnect: boolean;
  readonly disconnectLabel: string;
  readonly disconnectReason: string;
}

export const CORE_CAPABILITY_ROWS: readonly (readonly [string, string])[] = [
  ['live_quotes', 'Live Quotes'],
  ['historical_candles', 'Historical Candles'],
  ['portfolio_holdings', 'Portfolio Holdings'],
  ['open_positions', 'Open Positions'],
];

export const PREFERRED_PURPOSES: readonly { readonly key: string; readonly label: string }[] = [
  { key: 'live_quotes', label: 'Live Quotes' },
  { key: 'historical_candles', label: 'Historical Candles' },
  { key: 'portfolio_holdings', label: 'Portfolio Holdings' },
  { key: 'open_positions', label: 'Open Positions' },
];

export function formatTimestamp(iso: string | null | undefined, fallback = 'Unavailable'): string {
  if (!iso) return fallback;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleString('en-IN', { hour12: false });
}

export function deriveAuthBadge(provider: BrokerProviderStatus): BadgeDescriptor {
  const conn = String(provider.connection_state || 'NOT_CONFIGURED').toUpperCase();
  const diag = provider.diagnostics ?? {};
  if (diag.auth_expired === true) {
    return { label: 'SESSION_EXPIRED', variant: 'warning' };
  }
  if (conn === 'ERROR') {
    return { label: 'ERROR', variant: 'danger' };
  }
  if (provider.authenticated || conn === 'AUTHENTICATED' || conn === 'CONNECTED') {
    return { label: 'AUTHENTICATED', variant: 'success' };
  }
  if (conn === 'AUTH_REQUIRED' && diag.ready_for_authentication === true) {
    return { label: 'READY_FOR_AUTHENTICATION', variant: 'info' };
  }
  if (conn === 'AUTH_REQUIRED') {
    return { label: 'AUTH_REQUIRED', variant: 'warning' };
  }
  return { label: 'NOT_CONFIGURED', variant: 'neutral' };
}

export function deriveDataBadge(provider: BrokerProviderStatus): BadgeDescriptor {
  const conn = String(provider.connection_state || 'NOT_CONFIGURED').toUpperCase();
  if (provider.data_connected && conn === 'CONNECTED') {
    return { label: 'CONNECTED', variant: 'success' };
  }
  if (conn === 'NOT_CONFIGURED') {
    return { label: 'NOT_CONFIGURED', variant: 'neutral' };
  }
  if (conn === 'DISCONNECTED' || conn === 'AUTHENTICATED') {
    return { label: 'DISCONNECTED', variant: 'warning' };
  }
  if (conn === 'UNKNOWN') {
    return { label: 'UNKNOWN', variant: 'neutral' };
  }
  return { label: 'UNAVAILABLE', variant: 'warning' };
}

export function derivePortfolioBadge(provider: BrokerProviderStatus): BadgeDescriptor {
  const caps = provider.capabilities ?? {};
  const canPortfolio = caps.portfolio_holdings === 'SUPPORTED' || caps.open_positions === 'SUPPORTED';
  if (provider.authenticated && canPortfolio) {
    return { label: 'PORTFOLIO_AVAILABLE', variant: 'success' };
  }
  return { label: 'PORTFOLIO_UNAVAILABLE', variant: 'neutral' };
}

export function capabilityBadgeVariant(state: string | undefined): BadgeVariant {
  const s = String(state || 'NOT_VERIFIED').toUpperCase();
  if (s === 'SUPPORTED') return 'success';
  if (s === 'NOT_CONFIGURED' || s === 'NOT_VERIFIED') return 'warning';
  return 'neutral';
}

export function readinessBadgeVariant(code: string): BadgeVariant {
  const s = code.toUpperCase();
  if (s === 'LIVE_DATA_READY') return 'success';
  if (s === 'HISTORICAL_ONLY' || s === 'WAITING_FOR_MARKET_SESSION' || s === 'WAITING_FOR_LIVE_FEED') {
    return 'info';
  }
  if (s === 'AUTHENTICATION_REQUIRED' || s === 'LIVE_DATA_STALE' || s === 'CAPABILITY_UNAVAILABLE') {
    return 'warning';
  }
  return 'neutral';
}

export function deriveProviderActionState(provider: BrokerProviderStatus): ProviderActionInfo {
  const pid = String(provider.provider_id || '').toLowerCase();
  const conn = String(provider.connection_state || 'NOT_CONFIGURED').toUpperCase();
  const caps = provider.capabilities ?? {};
  const diag = provider.diagnostics ?? {};
  const authCap = String(caps.authentication || 'NOT_CONFIGURED').toUpperCase();

  if (pid === 'angel_one') {
    if (provider.authenticated) {
      return {
        canConnect: false,
        connectLabel: 'Connected',
        connectReason: 'Angel One session already authenticated.',
        canDisconnect: true,
        disconnectLabel: 'Disconnect',
        disconnectReason: 'Clear local Angel One JWT/WebSocket session without touching other brokers.',
      };
    }
    const configured = conn !== 'NOT_CONFIGURED' && authCap === 'SUPPORTED';
    return {
      canConnect: configured,
      connectLabel: 'Authenticate Angel One',
      connectReason: configured
        ? 'Explicitly authenticates SmartAPI session using Home Mac backend credentials.'
        : (provider.reason || 'Angel One backend credentials are not configured.'),
      canDisconnect: false,
      disconnectLabel: 'Disconnect',
      disconnectReason: 'No active Angel One session.',
    };
  }

  if (pid === 'groww') {
    if (provider.authenticated) {
      return {
        canConnect: false,
        connectLabel: 'Authenticated',
        connectReason: 'Groww session already active in memory.',
        canDisconnect: true,
        disconnectLabel: 'Disconnect',
        disconnectReason: 'Clear local in-memory Groww session only.',
      };
    }
    const canAuth =
      conn === 'AUTH_REQUIRED' &&
      authCap === 'SUPPORTED' &&
      (diag.ready_for_authentication === true || diag.auth_expired === true);
    return {
      canConnect: canAuth,
      connectLabel: 'Authenticate Groww',
      connectReason: canAuth
        ? 'Explicitly authenticates Groww API-key session on backend.'
        : (provider.reason || 'Groww credentials are not configured on backend.'),
      canDisconnect: false,
      disconnectLabel: 'Disconnect',
      disconnectReason: 'No active Groww session.',
    };
  }

  return {
    canConnect: false,
    connectLabel: 'Connect Disabled',
    connectReason: provider.reason || 'Provider connection is not configured.',
    canDisconnect: false,
    disconnectLabel: 'Disconnect',
    disconnectReason: 'No active session.',
  };
}
