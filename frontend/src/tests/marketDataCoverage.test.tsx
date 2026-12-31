import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  BrokerConnectionsPanel,
  DataFreshnessIndicator,
  MarketDataStatusPanel,
  SymbolCoveragePanel,
} from '../features/brokers/components';
import { useBrokerStore } from '../features/brokers/stores/useBrokerStore';
import { useAppStore } from '../stores/useAppStore';
import type { BrokersStatusResponse, SymbolCoverageResponse } from '../types';

function makeStatusPayload(overrides: Partial<BrokersStatusResponse> = {}): BrokersStatusResponse {
  return {
    order_execution_enabled: false,
    read_only: true,
    evaluated_at_utc: '2026-12-31T11:40:00Z',
    preferences: {
      market_data: 'angel_one',
      live_quotes: 'angel_one',
    },
    providers: [
      {
        provider_id: 'angel_one',
        display_name: 'Angel One SmartAPI',
        connection_state: 'CONNECTED',
        authenticated: true,
        data_connected: true,
        read_only: true,
        capabilities: {
          authentication: 'SUPPORTED',
          live_quotes: 'SUPPORTED',
          historical_candles: 'SUPPORTED',
        },
        diagnostics: {
          ws_running: true,
          transport_status: 'SOCKET_CONNECTED',
          valid_tick_count: 14,
          subscribed_instrument_count: 54,
        },
      },
    ],
    market_data_routing: {
      status: {
        selected_broker: 'angel_one',
        selected_broker_display: 'Angel One SmartAPI',
        authenticated: true,
        live_data_capability: 'AVAILABLE',
        live_data_readiness: 'LIVE_DATA_READY',
        market_session: 'REGULAR_MARKET_HOURS',
        active_live_source: 'ANGEL_ONE_WS',
        live_available: true,
        freshness_state: 'LIVE',
        latest_observation_timestamp: '2026-12-31T11:39:55Z',
        exchange_session_date: '2026-12-28',
        unavailable_reason: null,
        historical_fallback: {
          source: 'PUBLIC_NSE_EOD',
          archive_source: 'candidate_34',
          exchange_session_date: '2026-12-28',
          data_freshness: 'HISTORICAL_EOD',
          synced_for_today: false,
        },
        cross_broker_fallback_used: false,
        order_execution_enabled: false,
      },
      capability_matrix: {},
    },
    ...overrides,
  };
}

function makeCoveragePayload(overrides: Partial<SymbolCoverageResponse> = {}): SymbolCoverageResponse {
  return {
    selected_broker: 'angel_one',
    market_session: 'REGULAR_MARKET_HOURS',
    historical_eod_session: '2026-12-28',
    summary: {
      total: 3,
      live_ready: 1,
      waiting: 1,
      unsupported: 0,
      auth_required: 0,
      stale_or_unavailable: 1,
    },
    symbols: [
      {
        symbol: 'NIFTY 50',
        exchange: 'NSE',
        selected_broker: 'angel_one',
        coverage_state: 'LIVE_DATA_READY',
        broker_capability: 'SUPPORTED',
        subscription_status: 'SUBSCRIBED',
        subscription_lifecycle_state: 'LIVE_DATA_READY',
        user_requested: false,
        token_mapping_valid: true,
        last_observation_timestamp: '2026-12-31T11:39:55Z',
        exchange_timestamp: '2026-12-31T11:39:54Z',
        observation_freshness: 'FRESH',
        age_seconds: 5,
        data_source: 'ANGEL_ONE_WS',
        live_ready: true,
        historical_eod_session: '2026-12-28',
        unavailable_reason: null,
        cross_broker_fallback_used: false,
        order_execution_enabled: false,
      },
      {
        symbol: 'TCS',
        exchange: 'NSE',
        selected_broker: 'angel_one',
        coverage_state: 'WAITING_FOR_FIRST_TICK',
        broker_capability: 'SUPPORTED',
        subscription_status: 'SUBSCRIBED',
        subscription_lifecycle_state: 'WAITING_FOR_FIRST_TICK',
        user_requested: true,
        token_mapping_valid: true,
        last_observation_timestamp: null,
        exchange_timestamp: null,
        observation_freshness: 'UNAVAILABLE',
        age_seconds: null,
        data_source: 'ANGEL_ONE_WS',
        live_ready: false,
        historical_eod_session: '2026-12-28',
        unavailable_reason: 'Waiting for first tick after subscription.',
        cross_broker_fallback_used: false,
        order_execution_enabled: false,
      },
      {
        symbol: 'INFY',
        exchange: 'NSE',
        selected_broker: 'angel_one',
        coverage_state: 'LIVE_DATA_STALE',
        broker_capability: 'SUPPORTED',
        subscription_status: 'SUBSCRIBED',
        subscription_lifecycle_state: 'LIVE_DATA_STALE',
        user_requested: false,
        token_mapping_valid: true,
        last_observation_timestamp: '2026-12-31T11:30:00Z',
        exchange_timestamp: null,
        observation_freshness: 'STALE',
        age_seconds: 595,
        data_source: 'ANGEL_ONE_WS',
        live_ready: false,
        historical_eod_session: '2026-12-28',
        unavailable_reason: 'Latest tick exceeded freshness window.',
        cross_broker_fallback_used: false,
        order_execution_enabled: false,
      },
    ],
    subscription_queue: {
      selected_broker: 'angel_one',
      queue_capacity: 50,
      total_tracked: 1,
      active_count: 1,
      broker_subscription_limit: 1000,
      subscriptions: [],
      cross_broker_fallback_used: false,
      auto_subscribe_enabled: false,
      read_only: true,
      order_execution_enabled: false,
    },
    cross_broker_fallback_used: false,
    auto_broker_auth: false,
    read_only: true,
    order_execution_enabled: false,
    ...overrides,
  };
}

describe('Chunk 5 Feature 2: Market-Data Status & Symbol-Level Live Quote Coverage', () => {
  beforeEach(() => {
    useBrokerStore.getState().reset();
    useAppStore.setState({ ownerAuthStatus: 'authorized' });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders MarketDataStatusPanel with broker, auth, WS, tick activity, and non-LIVE historical fallback', () => {
    render(<MarketDataStatusPanel payload={makeStatusPayload()} />);

    expect(screen.getByText('Market-Data Status')).toBeInTheDocument();
    expect(screen.getByText('Angel One SmartAPI')).toBeInTheDocument();
    expect(screen.getByText('Authenticated')).toBeInTheDocument();
    expect(screen.getByText('Connected · WS: Connected')).toBeInTheDocument();
    expect(screen.getByText('Receiving ticks')).toBeInTheDocument();
    expect(screen.getByText('Ticks: 14 · Baseline subs: 54')).toBeInTheDocument();
    expect(screen.getByText('ANGEL_ONE_WS')).toBeInTheDocument();
    expect(screen.getByText(/never labelled LIVE/i)).toBeInTheDocument();
  });

  it('renders all DataFreshnessIndicator states accurately', () => {
    const { rerender } = render(<DataFreshnessIndicator freshness="FRESH" ageSeconds={4} showDescription />);
    expect(screen.getByText('Fresh (4s)')).toBeInTheDocument();
    expect(screen.getByText('Recent data is available.')).toBeInTheDocument();

    rerender(<DataFreshnessIndicator freshness="STALE" showDescription />);
    expect(screen.getByText('Stale')).toBeInTheDocument();

    rerender(<DataFreshnessIndicator freshness="HISTORICAL_EOD" showDescription />);
    expect(screen.getByText('Historical EOD')).toBeInTheDocument();
    expect(screen.getByText('Last available end-of-day data is being displayed.')).toBeInTheDocument();

    rerender(<DataFreshnessIndicator freshness="UNAVAILABLE" showDescription />);
    expect(screen.getByText('Unavailable')).toBeInTheDocument();
  });

  it('loads symbol coverage without auto-subscribing or auto-switching brokers', async () => {
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async (url) => {
      if (url.includes('/api/brokers/status')) {
        return new Response(JSON.stringify(makeStatusPayload()), { status: 200 });
      }
      if (url.includes('/api/brokers/symbol-coverage')) {
        return new Response(JSON.stringify(makeCoveragePayload()), { status: 200 });
      }
      throw new Error(`Unexpected call: ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<BrokerConnectionsPanel />);

    await waitFor(() => {
      expect(screen.getByText('NIFTY 50')).toBeInTheDocument();
    });
    expect(screen.getByText('TCS')).toBeInTheDocument();
    expect(screen.getByText('INFY')).toBeInTheDocument();

    // Only GETs on mount — never POST /subscriptions or POST /preferences
    const methods = fetchMock.mock.calls.map(([, init]) => init?.method ?? 'GET');
    expect(methods.every((m) => m === 'GET')).toBe(true);

    // Baseline symbols (NIFTY 50, INFY) do NOT have Unsubscribe; only user_requested (TCS) does
    const unsubButtons = screen.getAllByRole('button', { name: 'Unsubscribe' });
    expect(unsubButtons).toHaveLength(1);
  });

  it('supports filtering and sorting in SymbolCoveragePanel and shows empty state', async () => {
    useBrokerStore.setState({ statusPayload: makeStatusPayload() });
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify(makeCoveragePayload()), { status: 200 })),
    );

    render(<SymbolCoveragePanel />);

    await waitFor(() => {
      expect(screen.getByText('NIFTY 50')).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText('Filter by coverage state'), {
      target: { value: 'WAITING' },
    });
    expect(screen.getByText('TCS')).toBeInTheDocument();
    expect(screen.queryByText('NIFTY 50')).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Filter symbols'), {
      target: { value: 'ZZZZ' },
    });
    expect(screen.getByText('No matching symbols')).toBeInTheDocument();
  });

  it('handles explicit Subscribe, duplicate submission prevention, and Unsubscribe', async () => {
    useBrokerStore.setState({ statusPayload: makeStatusPayload() });
    let resolveSub!: (res: Response) => void;
    const postCalls: string[] = [];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        const method = init?.method ?? 'GET';
        if (method === 'POST') {
          postCalls.push(`${method} ${url}`);
        }
        if (url.includes('/api/brokers/symbol-coverage')) {
          return new Response(JSON.stringify(makeCoveragePayload()), { status: 200 });
        }
        if (url.endsWith('/api/brokers/subscriptions') && method === 'POST') {
          return await new Promise<Response>((resolve) => {
            resolveSub = resolve;
          });
        }
        if (url.endsWith('/api/brokers/subscriptions/unsubscribe') && method === 'POST') {
          return new Response(
            JSON.stringify({
              ok: true,
              selected_broker: 'angel_one',
              unsubscribed: ['TCS'],
              preserved_baseline: ['NIFTY 50'],
              cross_broker_fallback_used: false,
            }),
            { status: 200 },
          );
        }
        throw new Error(`Unexpected call: ${method} ${url}`);
      }),
    );

    render(<SymbolCoveragePanel />);

    await waitFor(() => {
      expect(screen.getByText('TCS')).toBeInTheDocument();
    });

    const input = screen.getByLabelText('NSE symbols to subscribe');
    fireEvent.change(input, { target: { value: 'MARUTI' } });

    const subBtn = screen.getByRole('button', { name: 'Subscribe' });
    fireEvent.click(subBtn);
    // Duplicate click while pending should be ignored
    fireEvent.click(subBtn);

    expect(postCalls).toEqual(['POST /api/brokers/subscriptions']);

    resolveSub(
      new Response(
        JSON.stringify({
          ok: true,
          selected_broker: 'angel_one',
          results: [{ symbol: 'MARUTI', exchange: 'NSE', state: 'QUEUED', reason: null }],
          cross_broker_fallback_used: false,
        }),
        { status: 200 },
      ),
    );

    await waitFor(() => {
      expect(screen.getByText('MARUTI: QUEUED')).toBeInTheDocument();
    });

    // Now test explicit Unsubscribe on user_requested TCS
    fireEvent.click(screen.getByRole('button', { name: 'Unsubscribe' }));
    await waitFor(() => {
      expect(screen.getByText(/Unsubscribed TCS\./)).toBeInTheDocument();
    });
    expect(screen.getByText(/Baseline preserved: NIFTY 50\./)).toBeInTheDocument();
  });

  it('surfaces subscription rejection without silent retries', async () => {
    useBrokerStore.setState({ statusPayload: makeStatusPayload() });
    const postCalls: string[] = [];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === 'POST') postCalls.push(url);
        if (url.includes('/api/brokers/symbol-coverage')) {
          return new Response(JSON.stringify(makeCoveragePayload()), { status: 200 });
        }
        if (url.endsWith('/api/brokers/subscriptions')) {
          return new Response(JSON.stringify({ error: 'Broker session limit reached.' }), { status: 400 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<SymbolCoveragePanel />);

    await waitFor(() => {
      expect(screen.getByText('TCS')).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText('NSE symbols to subscribe'), { target: { value: 'RELIANCE' } });
    fireEvent.click(screen.getByRole('button', { name: 'Subscribe' }));

    await waitFor(() => {
      expect(screen.getByText('Broker session limit reached.')).toBeInTheDocument();
    });
    expect(postCalls).toHaveLength(1);
  });

  it('displays error state and protects against stale out-of-order coverage responses', async () => {
    useBrokerStore.setState({ statusPayload: makeStatusPayload() });
    let resolveFirst!: (res: Response) => void;
    let callCount = 0;

    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (!url.includes('/api/brokers/symbol-coverage')) {
          throw new Error(`Unexpected call: ${url}`);
        }
        callCount += 1;
        if (callCount === 1) {
          return await new Promise<Response>((resolve) => {
            resolveFirst = resolve;
          });
        }
        if (callCount === 2) {
          const base = makeCoveragePayload();
          const firstSym = base.symbols[0];
          if (!firstSym) throw new Error('Expected base symbol');
          return new Response(
            JSON.stringify(
              makeCoveragePayload({
                symbols: [
                  {
                    ...firstSym,
                    symbol: 'RELIANCE',
                  },
                ],
              }),
            ),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify({ error: 'Coverage timeout' }), { status: 504 });
      }),
    );

    render(<SymbolCoveragePanel />);

    // Trigger second coverage request while first is still in flight
    void useBrokerStore.getState().fetchSymbolCoverage({ expectedBroker: 'angel_one' });

    await waitFor(() => {
      expect(screen.getByText('RELIANCE')).toBeInTheDocument();
    });

    // Now resolve the older first request with TCS/INFY — stale response must be ignored
    resolveFirst(new Response(JSON.stringify(makeCoveragePayload()), { status: 200 }));
    await waitFor(() => {
      expect(screen.getByText('RELIANCE')).toBeInTheDocument();
    });
    expect(screen.queryByText('TCS')).not.toBeInTheDocument();

    // Third request fails -> preserves prior matching coverage with STALE indicator
    fireEvent.click(screen.getByRole('button', { name: 'Refresh Coverage' }));
    await waitFor(() => {
      expect(screen.getByText(/STALE \(Coverage timeout\)/)).toBeInTheDocument();
    });
  });
});
