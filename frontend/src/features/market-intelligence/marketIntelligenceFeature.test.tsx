import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../../app/App';
import { ThemeProvider } from '../../app/providers/ThemeProvider';
import { useBrokerStore } from '../brokers/stores/useBrokerStore';
import { useWorkspaceStore } from '../../stores/useWorkspaceStore';
import type {
  BrokersStatusResponse,
  MarketIntelligenceResponse,
  ScanResponse,
} from '../../types';
import { IndexOverviewPanel } from './components/IndexOverviewPanel';
import { MarketIntelligencePage } from './components/MarketIntelligencePage';
import { MarketSessionStatus } from './components/MarketSessionStatus';
import { resolveWorkspaceMode } from './hooks/useWorkspaceMode';

function makeStatusPayload(opts: {
  selectedBroker?: string | null;
  authenticated?: boolean;
  liveAvailable?: boolean;
  readiness?: string;
  freshness?: string;
  marketSession?: string;
  eodDate?: string | null;
  unavailableReason?: string | null;
} = {}): BrokersStatusResponse {
  const {
    selectedBroker = null,
    authenticated = false,
    liveAvailable = false,
    readiness = 'NO_BROKER_SELECTED',
    freshness = 'UNAVAILABLE',
    marketSession = 'MARKET_CLOSED',
    eodDate = '2026-12-28',
    unavailableReason = 'Outside NSE regular hours',
  } = opts;

  return {
    order_execution_enabled: false,
    read_only: true,
    evaluated_at_utc: '2026-12-31T12:00:00Z',
    preferences: { market_data: selectedBroker },
    providers: [],
    market_data_routing: {
      status: {
        selected_broker: selectedBroker,
        selected_broker_display: selectedBroker === 'angel_one' ? 'Angel One SmartAPI' : 'None selected',
        authenticated,
        live_data_capability: liveAvailable ? 'AVAILABLE' : 'UNAVAILABLE',
        live_data_readiness: readiness,
        market_session: marketSession,
        active_live_source: liveAvailable ? 'ANGEL_ONE_WS' : null,
        live_available: liveAvailable,
        freshness_state: freshness,
        latest_observation_timestamp: liveAvailable || freshness === 'STALE' ? '2026-12-31T11:55:00Z' : null,
        exchange_session_date: eodDate,
        unavailable_reason: unavailableReason,
        historical_fallback: {
          source: 'PUBLIC_NSE_EOD',
          archive_source: 'candidate_34',
          exchange_session_date: eodDate,
          data_freshness: 'HISTORICAL_EOD',
          synced_for_today: false,
        },
        cross_broker_fallback_used: false,
        order_execution_enabled: false,
      },
      capability_matrix: {},
    },
  };
}

function makeScanPayload(opts: { live?: boolean } = {}): ScanResponse {
  return {
    data_status: opts.live ? 'LIVE' : 'HISTORICAL_EOD',
    data_source: opts.live ? 'ANGEL_ONE_WS' : 'PUBLIC_NSE_EOD',
    engine_status: 'OK',
    indices: opts.live
      ? [
          { name: 'NIFTY 50', ltp: 25410.5, open: 25350, high: 25440, low: 25310, change_pct: 0.42 },
          { name: 'NIFTY BANK', ltp: 53120.0, open: 52980, high: 53200, low: 52890, change_pct: 0.25 },
        ]
      : [],
    signals: {},
    top_movers: [],
    top_swing_setups: [],
    top_options_setups: [],
    avoid_or_vetoed: [],
    all_watchlist_stocks: [],
    failure_reasons: [],
    warnings: [],
    server_time: '2026-12-31T12:00:00Z',
  };
}

function makeIntelPayload(opts: {
  status?: 'AVAILABLE' | 'UNAVAILABLE';
  sessionDate?: string | null;
  archiveSource?: string;
  niftyClose?: number;
} = {}): MarketIntelligenceResponse {
  const {
    status = 'AVAILABLE',
    sessionDate = '2026-12-28',
    archiveSource = 'candidate_34',
    niftyClose = 25390.65,
  } = opts;

  if (status === 'UNAVAILABLE') {
    return {
      status: 'UNAVAILABLE',
      archive_source: archiveSource,
      session_date: null,
      available_dates: [],
      date_range: null,
      reason: 'No historical EOD archive available.',
    };
  }

  return {
    status: 'AVAILABLE',
    archive_source: archiveSource,
    session_date: sessionDate,
    available_dates: ['2026-12-28', '2026-12-26'],
    date_range: { start: '2026-11-04', end: '2026-12-28' },
    freshness_notice: 'Public NSE EOD research data only — never labelled LIVE.',
    market_overview: {
      index_snapshot: {
        'Nifty 50': { close: niftyClose, open: 25300, high: 25420, low: 25280 },
        'Nifty Bank': { close: 52950.1, open: 52800, high: 53010, low: 52750 },
      },
      advances: 1022,
      declines: 1752,
      unchanged: 44,
      advance_decline_ratio: 0.58,
      pct_advancing: 36.27,
      pct_above_5_sma: 28.1,
      pct_above_20_sma: 20.57,
      pct_above_50_sma: 19.4,
      new_20d_closing_highs: 12,
      new_20d_closing_lows: 45,
      eligible_count: 2818,
      excluded_count: 14,
      zero_or_missing_volume_count: 0,
      available_history_sessions: 36,
    },
  };
}

describe('Chunk 5 Feature 3: Market Intelligence & Historical/Live Workspace Selection', () => {
  beforeEach(() => {
    useBrokerStore.getState().reset();
    useWorkspaceStore.setState({
      activeWorkspace: 'overview',
      activeTab: 'intelligence',
      workspaceMode: 'AUTO',
      sidebarOpen: false,
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('AUTO selects Live Market only when backend readiness conditions are satisfied', () => {
    const liveStatus = makeStatusPayload({
      selectedBroker: 'angel_one',
      authenticated: true,
      liveAvailable: true,
      readiness: 'LIVE_DATA_READY',
      freshness: 'LIVE',
      marketSession: 'REGULAR_MARKET_HOURS',
      unavailableReason: null,
    }).market_data_routing!.status;

    const res = resolveWorkspaceMode({
      requestedMode: 'AUTO',
      routingStatus: liveStatus,
      intelligenceData: makeIntelPayload(),
    });
    expect(res.activeSource).toBe('LIVE_MARKET');
    expect(res.liveReady).toBe(true);

    // Authenticated broker alone without live_available / LIVE_DATA_READY does NOT select LIVE_MARKET
    const authOnly = makeStatusPayload({
      selectedBroker: 'angel_one',
      authenticated: true,
      liveAvailable: false,
      readiness: 'WAITING_FOR_LIVE_FEED',
      freshness: 'UNAVAILABLE',
      marketSession: 'REGULAR_MARKET_HOURS',
    }).market_data_routing!.status;

    const resAuthOnly = resolveWorkspaceMode({
      requestedMode: 'AUTO',
      routingStatus: authOnly,
      intelligenceData: makeIntelPayload(),
    });
    expect(resAuthOnly.activeSource).toBe('HISTORICAL_EOD');
    expect(resAuthOnly.liveReady).toBe(false);
  });

  it('AUTO selects Historical EOD when live readiness fails and historical data is available', () => {
    const res = resolveWorkspaceMode({
      requestedMode: 'AUTO',
      routingStatus: makeStatusPayload().market_data_routing!.status,
      intelligenceData: makeIntelPayload(),
    });
    expect(res.activeSource).toBe('HISTORICAL_EOD');
    expect(res.historicalAvailable).toBe(true);
  });

  it('AUTO displays unavailable when neither live nor historical data is usable', () => {
    const res = resolveWorkspaceMode({
      requestedMode: 'AUTO',
      routingStatus: makeStatusPayload({ eodDate: null }).market_data_routing!.status,
      intelligenceData: makeIntelPayload({ status: 'UNAVAILABLE' }),
    });
    expect(res.activeSource).toBe('UNAVAILABLE');
  });

  it('explicit LIVE_MARKET never labels EOD data as live and explains unavailability', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/brokers/status')) {
          return new Response(JSON.stringify(makeStatusPayload()), { status: 200 });
        }
        if (url.includes('/api/scan')) {
          return new Response(JSON.stringify(makeScanPayload({ live: false })), { status: 200 });
        }
        if (url.includes('/api/public-eod/intelligence')) {
          return new Response(JSON.stringify(makeIntelPayload()), { status: 200 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<MarketIntelligencePage />);

    await waitFor(() => {
      expect(screen.getByText('USING HISTORICAL EOD')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Live Market' }));

    expect(screen.getByText('Live data is not available')).toBeInTheDocument();
    expect(screen.queryByText('LIVE MARKET ACTIVE')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'View Historical EOD' })).toBeInTheDocument();
  });

  it('explicit HISTORICAL_EOD displays the archive session date and breadth', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/brokers/status')) {
          return new Response(JSON.stringify(makeStatusPayload()), { status: 200 });
        }
        if (url.includes('/api/scan')) {
          return new Response(JSON.stringify(makeScanPayload({ live: false })), { status: 200 });
        }
        if (url.includes('/api/public-eod/intelligence')) {
          return new Response(JSON.stringify(makeIntelPayload({ sessionDate: '2026-12-28' })), { status: 200 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<MarketIntelligencePage />);

    await waitFor(() => {
      expect(screen.getByText(/Historical EOD — latest archived session: 2026-12-28/)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Historical EOD' }));
    expect(screen.queryByText('Index Overview (Historical EOD)')).not.toBeInTheDocument();
    const ohlcToggle = screen.getByRole('button', { name: /Index Details \/ OHLC/ });
    expect(ohlcToggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(ohlcToggle);
    expect(ohlcToggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('1022 Adv / 1752 Dec / 44 Unch')).toBeInTheDocument();
  });

  it('renders market-closed state and UNKNOWN when session information is missing', () => {
    const { rerender } = render(
      <MarketSessionStatus marketSession="MARKET_CLOSED" exchangeSessionDate="2026-12-28" />,
    );
    expect(screen.getByText('Market closed')).toBeInTheDocument();
    expect(screen.getByText('Timezone: Asia/Kolkata (IST)')).toBeInTheDocument();

    rerender(<MarketSessionStatus marketSession={undefined} exchangeSessionDate={null} />);
    expect(screen.getByText('UNKNOWN')).toBeInTheDocument();
    expect(screen.getByText('Exchange date: Unavailable')).toBeInTheDocument();
  });

  it('does not label stale market data as LIVE', async () => {
    const staleStatus = makeStatusPayload({
      selectedBroker: 'angel_one',
      authenticated: true,
      liveAvailable: false,
      readiness: 'LIVE_DATA_STALE',
      freshness: 'STALE',
      marketSession: 'REGULAR_MARKET_HOURS',
      unavailableReason: 'Latest tick is stale.',
    });

    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/brokers/status')) {
          return new Response(JSON.stringify(staleStatus), { status: 200 });
        }
        if (url.includes('/api/scan')) {
          return new Response(JSON.stringify(makeScanPayload({ live: false })), { status: 200 });
        }
        if (url.includes('/api/public-eod/intelligence')) {
          return new Response(JSON.stringify(makeIntelPayload()), { status: 200 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<MarketIntelligencePage />);

    await waitFor(() => {
      expect(screen.getByText('USING HISTORICAL EOD')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Live Market' }));
    expect(screen.getByText('Stale')).toBeInTheDocument();
    expect(screen.queryByText('LIVE MARKET ACTIVE')).not.toBeInTheDocument();
  });

  it('workspace changes never trigger broker authentication or symbol subscriptions', async () => {
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async (url) => {
      if (url.includes('/api/brokers/status')) {
        return new Response(JSON.stringify(makeStatusPayload()), { status: 200 });
      }
      if (url.includes('/api/scan')) {
        return new Response(JSON.stringify(makeScanPayload()), { status: 200 });
      }
      if (url.includes('/api/public-eod/intelligence')) {
        return new Response(JSON.stringify(makeIntelPayload()), { status: 200 });
      }
      throw new Error(`Unexpected call: ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <ThemeProvider>
        <App />
      </ThemeProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText('USING HISTORICAL EOD')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole('button', { name: 'Live Market' }));
    fireEvent.click(screen.getByRole('button', { name: 'Historical EOD' }));
    fireEvent.click(screen.getByRole('button', { name: 'Auto' }));

    const urls = fetchMock.mock.calls.map(([u]) => u);
    expect(urls.some((u) => u.includes('/authenticate'))).toBe(false);
    expect(urls.some((u) => u.includes('/subscriptions'))).toBe(false);
    expect(urls.some((u) => u.includes('/preferences'))).toBe(false);
  });

  it('displays loading state initially and understandable error on failed requests', async () => {
    let resolveIntel!: (res: Response) => void;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/brokers/status')) {
          return new Response(JSON.stringify(makeStatusPayload()), { status: 200 });
        }
        if (url.includes('/api/scan')) {
          return new Response(JSON.stringify(makeScanPayload()), { status: 200 });
        }
        if (url.includes('/api/public-eod/intelligence')) {
          return await new Promise<Response>((resolve) => {
            resolveIntel = resolve;
          });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<MarketIntelligencePage />);
    expect(screen.getByText('Loading market intelligence...')).toBeInTheDocument();

    await waitFor(() => {
      expect(typeof resolveIntel).toBe('function');
    });
    resolveIntel(new Response(JSON.stringify({ error: 'Intelligence service unreachable' }), { status: 503 }));

    await waitFor(() => {
      expect(screen.getByRole('alert')).toBeInTheDocument();
    });
    expect(screen.getByText('Intelligence service unreachable')).toBeInTheDocument();
  });

  it('prevents out-of-order responses from overwriting newer archive selections', async () => {
    let resolveSlow!: (res: Response) => void;

    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/brokers/status')) {
          return new Response(JSON.stringify(makeStatusPayload()), { status: 200 });
        }
        if (url.includes('/api/scan')) {
          return new Response(JSON.stringify(makeScanPayload()), { status: 200 });
        }
        if (url.includes('source=candidate_34')) {
          return new Response(
            JSON.stringify(makeIntelPayload({ archiveSource: 'candidate_34', niftyClose: 25390.65 })),
            { status: 200 },
          );
        }
        if (url.includes('source=candidate_30')) {
          return await new Promise<Response>((resolve) => {
            resolveSlow = resolve;
          });
        }
        if (url.includes('source=original_10')) {
          return new Response(
            JSON.stringify(makeIntelPayload({ archiveSource: 'original_10', niftyClose: 24111.11 })),
            { status: 200 },
          );
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<MarketIntelligencePage />);

    await waitFor(() => {
      expect(screen.getByLabelText('Historical EOD Archive')).toBeInTheDocument();
    });

    // Trigger slow request for candidate_30
    fireEvent.change(screen.getByLabelText('Historical EOD Archive'), {
      target: { value: 'candidate_30' },
    });

    await waitFor(() => {
      expect(typeof resolveSlow).toBe('function');
    });

    // Switch to original_10 while candidate_30 is still in flight
    fireEvent.change(screen.getByLabelText('Historical EOD Archive'), {
      target: { value: 'original_10' },
    });

    await waitFor(() => {
      expect(screen.getAllByText(/PUBLIC_NSE_EOD \(original_10\)/).length).toBeGreaterThanOrEqual(1);
    });

    // Resolve older candidate_30 response — must be ignored
    resolveSlow(
      new Response(JSON.stringify(makeIntelPayload({ archiveSource: 'candidate_30', niftyClose: 22999.99 })), {
        status: 200,
      }),
    );

    await waitFor(() => {
      expect(screen.getAllByText(/PUBLIC_NSE_EOD \(original_10\)/).length).toBeGreaterThanOrEqual(1);
    });
    expect(screen.queryByText(/PUBLIC_NSE_EOD \(candidate_30\)/)).not.toBeInTheDocument();
  });

  it('renders live /api/scan index prices from value field and keeps missing prices Unavailable', () => {
    const liveStatus = makeStatusPayload({
      selectedBroker: 'angel_one',
      authenticated: true,
      liveAvailable: true,
      readiness: 'LIVE_DATA_READY',
      freshness: 'LIVE',
      marketSession: 'REGULAR_MARKET_HOURS',
    }).market_data_routing!.status;

    const scanWithValues: ScanResponse = {
      ...makeScanPayload({ live: true }),
      indices: [
        { symbol: 'NIFTY 50', value: 25092.45, previous_close: 25078.65, change_pts: 13.8, change_pct: 0.06, data_source: 'REST_SNAPSHOT', last_updated_at: '2026-12-31T12:37:28' },
        { symbol: 'BANKNIFTY', value: 62366.9, previous_close: 62653.45, change_pts: -286.55, change_pct: -0.46, data_source: 'REST_SNAPSHOT', last_updated_at: '2026-12-31T12:37:28' },
        { symbol: 'FINNIFTY', value: 27450.1, change_pct: 0.25, data_source: 'REST_SNAPSHOT' },
        { symbol: 'MIDCPNIFTY', value: 13210.0, change_pct: -0.2, data_source: 'REST_SNAPSHOT' },
        { symbol: 'INDIA VIX', value: null, change_pct: 2.76, data_source: 'REST_SNAPSHOT' },
      ],
    };

    render(
      <IndexOverviewPanel
        resolution={{
          requestedMode: 'AUTO',
          activeSource: 'LIVE_MARKET',
          liveReady: true,
          historicalAvailable: true,
          reason: 'Live ready',
        }}
        routingStatus={liveStatus}
        scanData={scanWithValues}
        intelligenceData={null}
      />,
    );

    expect(screen.getByText('25,092.45')).toBeInTheDocument();
    expect(screen.getByText('62,366.9')).toBeInTheDocument();
    expect(screen.getByText('27,450.1')).toBeInTheDocument();
    expect(screen.getByText('13,210')).toBeInTheDocument();
    expect(screen.getByText('Unavailable')).toBeInTheDocument();
  });
});
