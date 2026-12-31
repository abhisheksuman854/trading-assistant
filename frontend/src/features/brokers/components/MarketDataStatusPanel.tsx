import { MetricCard, StatusIndicator } from '../../../components/shared';
import { Card } from '../../../components/ui';
import type { BrokersStatusResponse } from '../../../types';
import { formatTimestamp, readinessBadgeVariant } from '../utils/brokerPresentation';
import { DataFreshnessIndicator } from './DataFreshnessIndicator';

export interface MarketDataStatusPanelProps {
  readonly payload: BrokersStatusResponse;
}

export function MarketDataStatusPanel({ payload }: MarketDataStatusPanelProps) {
  const st = payload.market_data_routing?.status;
  const selectedId = st?.selected_broker ?? payload.preferences?.market_data ?? null;
  const selectedProvider = selectedId
    ? payload.providers.find((p) => p.provider_id === selectedId)
    : undefined;
  const diag = selectedProvider?.diagnostics ?? {};
  const hist = st?.historical_fallback;

  const readinessCode = String(
    st?.live_data_readiness ?? (selectedId ? 'LIVE_DATA_UNAVAILABLE' : 'NO_BROKER_SELECTED'),
  ).toUpperCase();

  const authLabel = st?.authenticated ? 'Authenticated' : 'Not Authenticated';
  const authHint = st?.authenticated
    ? 'Broker login is valid. Authentication alone does not guarantee live ticks.'
    : 'Broker login is required for live market data.';

  const dataConnected = Boolean(selectedProvider?.data_connected);
  const dataConnLabel = dataConnected
    ? 'Connected'
    : selectedId
      ? String(selectedProvider?.connection_state ?? 'Unavailable')
      : 'Unavailable';
  const dataConnHint = dataConnected
    ? 'Data connection is established.'
    : 'Data connection is not established.';

  const wsRunning = diag.ws_running === true || String(diag.transport_status ?? '') === 'SOCKET_CONNECTED';
  const wsLabel = wsRunning
    ? 'Connected'
    : diag.ws_running === false
      ? 'Stopped'
      : selectedId
        ? 'Unavailable'
        : 'Not Connected';
  const wsHint = wsRunning
    ? 'WebSocket is open; individual symbols still require subscriptions and fresh ticks.'
    : 'WebSocket feed is not active.';

  const tickCount = typeof diag.valid_tick_count === 'number' ? diag.valid_tick_count : null;
  const subCount = typeof diag.subscribed_instrument_count === 'number' ? diag.subscribed_instrument_count : null;
  const receivingTicks = Boolean(st?.live_available) || (tickCount !== null && tickCount > 0);
  const tickLabel = receivingTicks
    ? 'Receiving ticks'
    : selectedId
      ? 'No live ticks'
      : 'Idle';
  const tickHint =
    tickCount !== null || subCount !== null
      ? `Ticks: ${tickCount ?? 0} · Baseline subs: ${subCount ?? 0}`
      : receivingTicks
        ? 'Market updates are arriving.'
        : 'No verified symbol ticks received.';

  const currentSource = st?.live_available && st?.active_live_source
    ? st.active_live_source
    : `${hist?.source ?? 'PUBLIC_NSE_EOD'} (Historical EOD)`;

  return (
    <Card subtle className="space-y-3" aria-label="Market-Data Status">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-bold text-text-primary">Market-Data Status</h3>
            <StatusIndicator label={readinessCode} variant={readinessBadgeVariant(readinessCode)} />
            <DataFreshnessIndicator freshness={st?.freshness_state ?? 'UNAVAILABLE'} />
          </div>
          <p className="text-[11px] text-text-secondary">
            Live readiness requires an explicit broker selection, valid authentication, an active connection, and fresh symbol ticks.
          </p>
        </div>
        <span className="font-mono text-[11px] text-text-secondary">
          Session: {st?.market_session ?? 'UNKNOWN'}
        </span>
      </div>

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
        <MetricCard
          label="Selected Broker"
          value={st?.selected_broker_display ?? 'None selected'}
          detail={selectedId ? `Provider ID: ${selectedId}` : 'Choose a broker above to enable live routing.'}
        />
        <MetricCard
          label="Authentication"
          value={authLabel}
          detail={authHint}
        />
        <MetricCard
          label="Data & WebSocket"
          value={`${dataConnLabel} · WS: ${wsLabel}`}
          detail={`${dataConnHint} ${wsHint}`}
        />
        <MetricCard
          label="Tick Activity"
          value={tickLabel}
          detail={tickHint}
        />
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-surface/60 px-3 py-2 text-[11px]">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-text-secondary">
          <span>
            <b className="text-text-primary">Current Source:</b> {currentSource}
          </span>
          <span>
            <b className="text-text-primary">Last Received Data:</b>{' '}
            {formatTimestamp(st?.latest_observation_timestamp)}
          </span>
          <span className="inline-flex items-center gap-1.5">
            <b className="text-text-primary">Freshness:</b>
            <DataFreshnessIndicator freshness={st?.freshness_state ?? 'UNAVAILABLE'} showDescription />
          </span>
        </div>
      </div>

      <div className="rounded-lg border border-warning/30 bg-warning/5 px-3 py-2 text-[11px] text-warning">
        <b>Historical EOD Fallback:</b> Last available end-of-day data is available via{' '}
        <span className="font-mono">
          {hist?.source ?? 'PUBLIC_NSE_EOD'} ({hist?.archive_source ?? '--'} ·{' '}
          {hist?.exchange_session_date ?? '--'})
        </span>{' '}
        — never labelled LIVE.
      </div>
    </Card>
  );
}
