import { StatusIndicator } from '../../../components/shared';
import { Card, Select } from '../../../components/ui';
import type { BrokersStatusResponse } from '../../../types';
import { formatTimestamp, readinessBadgeVariant } from '../utils/brokerPresentation';

export interface BrokerSelectionCardProps {
  readonly payload: BrokersStatusResponse;
  readonly preferenceError: string | null;
  readonly ownerAuthorized?: boolean;
  readonly onSelectMarketDataBroker: (providerId: string | null) => void;
}

export function BrokerSelectionCard({
  payload,
  preferenceError,
  ownerAuthorized = false,
  onSelectMarketDataBroker,
}: BrokerSelectionCardProps) {
  const routing = payload.market_data_routing;
  const st = routing?.status;
  const selectedId = String(st?.selected_broker ?? payload.preferences?.market_data ?? '');
  const readinessCode = String(
    st?.live_data_readiness ?? (selectedId ? 'LIVE_DATA_UNAVAILABLE' : 'NO_BROKER_SELECTED'),
  ).toUpperCase();
  const capMatrix = routing?.capability_matrix ?? {};
  const selInfo = selectedId ? (capMatrix[selectedId] as Record<string, unknown> | undefined) : undefined;
  const selCaps = (selInfo?.capabilities as Record<string, string> | undefined) ?? {};
  const hist = st?.historical_fallback;

  return (
    <Card subtle className="space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <label htmlFor="brokersMarketDataSelect" className="text-sm font-bold text-text-primary">
              Selected Market-Data Broker
            </label>
            <StatusIndicator label={readinessCode} variant={readinessBadgeVariant(readinessCode)} />
          </div>
          <p className="text-[11px] text-text-secondary">
            Selecting a broker is separate from authenticating and separate from receiving fresh live ticks. TradeLens never switches brokers automatically.
          </p>
        </div>
        <Select
          id="brokersMarketDataSelect"
          aria-label="Select Market-Data Broker"
          value={selectedId}
          disabled={!ownerAuthorized}
          title={ownerAuthorized ? undefined : 'Unlock Home Mac Owner Access first.'}
          onChange={(ev) => {
            if (!ownerAuthorized) return;
            onSelectMarketDataBroker(ev.target.value || null);
          }}
          className="min-w-[220px] font-mono"
        >
          <option value="">No broker selected</option>
          {payload.providers.map((p) => (
            <option key={p.provider_id} value={p.provider_id}>
              {p.display_name} ({p.authenticated ? 'Authenticated' : 'Auth required'})
            </option>
          ))}
        </Select>
      </div>

      <p className="text-xs text-text-primary">
        {preferenceError ??
          st?.live_data_readiness_detail?.plain_english ??
          st?.unavailable_reason ??
          'No broker selected. Choose a broker to configure your market-data source.'}
      </p>

      <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-text-secondary">
        <span>
          <b>Selected:</b> {st?.selected_broker_display ?? 'None selected'}
        </span>
        <span>
          <b>Auth:</b> {st?.authenticated ? 'AUTHENTICATED' : 'NOT AUTHENTICATED'}
        </span>
        <span>
          <b>Live Quotes:</b> {selCaps.live_quote ?? st?.live_data_capability ?? 'UNAVAILABLE'}
        </span>
        <span>
          <b>Streaming:</b> {selCaps.websocket_streaming ?? 'UNAVAILABLE'}
        </span>
        <span>
          <b>Historical Candles:</b> {selCaps.historical_daily_candles ?? 'UNAVAILABLE'}
        </span>
        <span>
          <b>Market Session:</b> {st?.market_session ?? 'UNKNOWN'}
        </span>
        <span>
          <b>Latest Obs:</b> {formatTimestamp(st?.latest_observation_timestamp)}
        </span>
      </div>

      <p className="font-mono text-[11px] text-warning">
        Historical fallback: {hist?.source ?? 'PUBLIC_NSE_EOD'} ({hist?.archive_source ?? '--'} ·{' '}
        {hist?.exchange_session_date ?? '--'}) — never labelled LIVE.
      </p>
    </Card>
  );
}
