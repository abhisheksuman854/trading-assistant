import { useMemo } from 'react';
import { useWorkspaceStore, type WorkspaceMode } from '../../../stores/useWorkspaceStore';
import type { MarketDataRoutingStatus, MarketIntelligenceResponse } from '../../../types';
import type { WorkspaceResolution } from '../types/marketIntelligence';

export function resolveWorkspaceMode(params: {
  requestedMode: WorkspaceMode;
  routingStatus: MarketDataRoutingStatus | null;
  intelligenceData: MarketIntelligenceResponse | null;
}): WorkspaceResolution {
  const { requestedMode, routingStatus, intelligenceData } = params;

  const readinessCode = String(routingStatus?.live_data_readiness ?? '').toUpperCase();
  const freshnessCode = String(routingStatus?.freshness_state ?? '').toUpperCase();
  const liveReady =
    Boolean(routingStatus?.authenticated) &&
    Boolean(routingStatus?.live_available) &&
    readinessCode === 'LIVE_DATA_READY' &&
    (freshnessCode === 'LIVE' || freshnessCode === 'FRESH');

  const historicalAvailable =
    (intelligenceData?.status === 'AVAILABLE' && Boolean(intelligenceData.session_date)) ||
    Boolean(routingStatus?.historical_fallback?.exchange_session_date);

  if (requestedMode === 'LIVE_MARKET') {
    if (liveReady) {
      return {
        requestedMode,
        activeSource: 'LIVE_MARKET',
        liveReady,
        historicalAvailable,
        reason: 'Live Market selected: receiving verified live data from selected broker.',
      };
    }
    return {
      requestedMode,
      activeSource: 'UNAVAILABLE',
      liveReady,
      historicalAvailable,
      reason:
        routingStatus?.live_data_readiness_detail?.plain_english ??
        routingStatus?.unavailable_reason ??
        'Live data is not available. Select and authenticate a supported broker during market hours.',
    };
  }

  if (requestedMode === 'HISTORICAL_EOD') {
    if (historicalAvailable) {
      const eodDate =
        intelligenceData?.session_date ??
        routingStatus?.historical_fallback?.exchange_session_date ??
        'latest archived session';
      return {
        requestedMode,
        activeSource: 'HISTORICAL_EOD',
        liveReady,
        historicalAvailable,
        reason: `Historical EOD selected: displaying archived NSE data (${eodDate}).`,
      };
    }
    return {
      requestedMode,
      activeSource: 'UNAVAILABLE',
      liveReady,
      historicalAvailable,
      reason: intelligenceData?.reason ?? 'Historical EOD archive is currently unavailable.',
    };
  }

  // AUTO mode
  if (liveReady) {
    return {
      requestedMode,
      activeSource: 'LIVE_MARKET',
      liveReady,
      historicalAvailable,
      reason: 'Auto: Live market data is ready from your selected broker.',
    };
  }

  if (historicalAvailable) {
    const whyNotLive =
      routingStatus?.unavailable_reason ??
      routingStatus?.live_data_readiness_detail?.plain_english ??
      'Live feed not ready';
    return {
      requestedMode,
      activeSource: 'HISTORICAL_EOD',
      liveReady,
      historicalAvailable,
      reason: `Auto: Using historical market data (${whyNotLive}).`,
    };
  }

  return {
    requestedMode,
    activeSource: 'UNAVAILABLE',
    liveReady,
    historicalAvailable,
    reason: 'Auto: Neither live market data nor historical EOD data is available.',
  };
}

export function useWorkspaceMode(params: {
  routingStatus: MarketDataRoutingStatus | null;
  intelligenceData: MarketIntelligenceResponse | null;
}) {
  const workspaceMode = useWorkspaceStore((s) => s.workspaceMode);
  const setWorkspaceMode = useWorkspaceStore((s) => s.setWorkspaceMode);

  const resolution = useMemo(
    () =>
      resolveWorkspaceMode({
        requestedMode: workspaceMode,
        routingStatus: params.routingStatus,
        intelligenceData: params.intelligenceData,
      }),
    [workspaceMode, params.routingStatus, params.intelligenceData],
  );

  return {
    workspaceMode,
    setWorkspaceMode,
    resolution,
  };
}
