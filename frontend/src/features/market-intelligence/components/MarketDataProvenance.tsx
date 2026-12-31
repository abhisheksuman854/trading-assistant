import { StatusIndicator } from '../../../components/shared';
import { Card, Select } from '../../../components/ui';
import type { MarketDataRoutingStatus, MarketIntelligenceResponse } from '../../../types';
import { DataFreshnessIndicator } from '../../brokers/components';
import { formatTimestamp } from '../../brokers/utils/brokerPresentation';
import {
  ARCHIVE_SOURCE_OPTIONS,
  type ArchiveSourceId,
  type WorkspaceResolution,
} from '../types/marketIntelligence';

export interface MarketDataProvenanceProps {
  readonly resolution: WorkspaceResolution;
  readonly routingStatus: MarketDataRoutingStatus | null;
  readonly intelligenceData: MarketIntelligenceResponse | null;
  readonly archiveSource: ArchiveSourceId;
  readonly selectedDate: string;
  readonly onArchiveSourceChange: (source: ArchiveSourceId) => void;
  readonly onDateChange: (date: string) => void;
}

function buildProvenanceExplanation(params: {
  resolution: WorkspaceResolution;
  routingStatus: MarketDataRoutingStatus | null;
  intelligenceData: MarketIntelligenceResponse | null;
}): { readonly freshness: string; readonly message: string } {
  const { resolution, routingStatus, intelligenceData } = params;
  if (resolution.activeSource === 'LIVE_MARKET') {
    const freshness = String(routingStatus?.freshness_state ?? 'LIVE').toUpperCase();
    if (freshness === 'STALE') {
      return {
        freshness: 'STALE',
        message: `Stale — last update: ${formatTimestamp(routingStatus?.latest_observation_timestamp)}`,
      };
    }
    return {
      freshness,
      message: `Live data — received from selected broker (${routingStatus?.selected_broker_display ?? routingStatus?.selected_broker ?? 'Selected broker'})`,
    };
  }

  if (resolution.activeSource === 'HISTORICAL_EOD') {
    const sessionDate =
      intelligenceData?.session_date ??
      routingStatus?.historical_fallback?.exchange_session_date ??
      'Unknown date';
    return {
      freshness: 'HISTORICAL_EOD',
      message: `Historical EOD — latest archived session: ${sessionDate}`,
    };
  }

  const rawFreshness = String(routingStatus?.freshness_state ?? 'UNAVAILABLE').toUpperCase();
  if (rawFreshness === 'STALE') {
    return {
      freshness: 'STALE',
      message: `Stale — last update: ${formatTimestamp(routingStatus?.latest_observation_timestamp)}`,
    };
  }
  return {
    freshness: rawFreshness === 'LIVE' || rawFreshness === 'FRESH' ? 'UNAVAILABLE' : rawFreshness,
    message: 'Unavailable — no valid market-data source',
  };
}

export function MarketDataProvenance({
  resolution,
  routingStatus,
  intelligenceData,
  archiveSource,
  selectedDate,
  onArchiveSourceChange,
  onDateChange,
}: MarketDataProvenanceProps) {
  const prov = buildProvenanceExplanation({ resolution, routingStatus, intelligenceData });
  const availableDates = intelligenceData?.available_dates ?? [];

  return (
    <Card subtle className="space-y-2.5" aria-label="Market Data Freshness and Provenance">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-bold text-text-primary">Data Freshness &amp; Provenance:</span>
          <DataFreshnessIndicator freshness={prov.freshness} />
          <span className="text-xs text-text-primary">{prov.message}</span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <StatusIndicator
            label={
              routingStatus?.selected_broker_display
                ? `Broker: ${routingStatus.selected_broker_display}`
                : 'Broker: None selected'
            }
            variant={routingStatus?.authenticated ? 'info' : 'neutral'}
          />
        </div>
      </div>

      {resolution.activeSource === 'HISTORICAL_EOD' && (
        <div className="flex flex-wrap items-center gap-3 border-t border-border pt-2 text-xs">
          <label className="flex items-center gap-1.5 text-text-secondary">
            <span>Archive:</span>
            <Select
              aria-label="Historical EOD Archive"
              value={archiveSource}
              onChange={(ev) => onArchiveSourceChange(ev.target.value as ArchiveSourceId)}
              className="w-52 font-mono"
            >
              {ARCHIVE_SOURCE_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </Select>
          </label>

          {availableDates.length > 0 && (
            <label className="flex items-center gap-1.5 text-text-secondary">
              <span>Session Date:</span>
              <Select
                aria-label="Historical EOD Session Date"
                value={selectedDate || intelligenceData?.session_date || ''}
                onChange={(ev) => onDateChange(ev.target.value)}
                className="w-36 font-mono"
              >
                {availableDates.map((d) => (
                  <option key={d} value={d}>
                    {d}
                  </option>
                ))}
              </Select>
            </label>
          )}

          {intelligenceData?.date_range && (
            <span className="font-mono text-[11px] text-text-secondary">
              Range: {intelligenceData.date_range.start} to {intelligenceData.date_range.end}
            </span>
          )}
        </div>
      )}

      {intelligenceData?.freshness_notice && resolution.activeSource === 'HISTORICAL_EOD' && (
        <p className="font-mono text-[11px] text-warning">{intelligenceData.freshness_notice}</p>
      )}
    </Card>
  );
}
