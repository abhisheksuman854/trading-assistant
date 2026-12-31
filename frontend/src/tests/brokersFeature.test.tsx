import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../app/App';
import { ThemeProvider } from '../app/providers/ThemeProvider';
import { useBrokerStore } from '../features/brokers/stores/useBrokerStore';
import { useAppStore } from '../stores/useAppStore';
import { useWorkspaceStore } from '../stores/useWorkspaceStore';

function makeBrokerPayload(selectedBroker: string | null) {
  return {
    order_execution_enabled: false,
    read_only: true,
    evaluated_at_utc: '2026-12-31T11:40:00Z',
    preferences: {
      market_data: selectedBroker,
      live_quotes: selectedBroker,
      historical_candles: selectedBroker,
      portfolio_holdings: null,
      open_positions: null,
    },
    preference_eligibility: {
      live_quotes: {
        angel_one: { usable: true, capability_state: 'SUPPORTED', connection_state: 'CONNECTED' },
        groww: { usable: false, capability_state: 'NOT_CONFIGURED', connection_state: 'AUTH_REQUIRED' },
        zerodha: { usable: false, capability_state: 'NOT_CONFIGURED', connection_state: 'NOT_CONFIGURED' },
      },
      historical_candles: {},
      portfolio_holdings: {},
      open_positions: {},
    },
    providers: [
      {
        provider_id: 'angel_one',
        display_name: 'Angel One SmartAPI',
        connection_state: 'CONNECTED',
        authenticated: true,
        data_connected: true,
        read_only: true,
        last_authenticated_at: '2026-12-31T10:38:24Z',
        last_known_data_timestamp: '2026-12-31T10:38:42Z',
        capabilities: {
          authentication: 'SUPPORTED',
          live_quotes: 'SUPPORTED',
          historical_candles: 'SUPPORTED',
          portfolio_holdings: 'UNSUPPORTED',
          open_positions: 'SUPPORTED',
        },
        diagnostics: { freshness_status: 'FRESH' },
      },
      {
        provider_id: 'groww',
        display_name: 'Groww',
        connection_state: 'AUTH_REQUIRED',
        authenticated: false,
        data_connected: false,
        read_only: true,
        capabilities: {
          authentication: 'SUPPORTED',
          live_quotes: 'NOT_CONFIGURED',
          historical_candles: 'NOT_VERIFIED',
          portfolio_holdings: 'NOT_VERIFIED',
          open_positions: 'NOT_VERIFIED',
        },
        diagnostics: { ready_for_authentication: true, freshness_status: 'UNAVAILABLE' },
      },
      {
        provider_id: 'zerodha',
        display_name: 'Zerodha Kite',
        connection_state: 'NOT_CONFIGURED',
        authenticated: false,
        data_connected: false,
        read_only: true,
        capabilities: {
          authentication: 'NOT_CONFIGURED',
          live_quotes: 'NOT_CONFIGURED',
          historical_candles: 'NOT_CONFIGURED',
          portfolio_holdings: 'SUPPORTED',
          open_positions: 'SUPPORTED',
        },
        diagnostics: { freshness_status: 'UNAVAILABLE' },
      },
    ],
    market_data_routing: {
      status: {
        selected_broker: selectedBroker,
        selected_broker_display: selectedBroker === 'angel_one' ? 'Angel One SmartAPI' : 'None selected',
        authenticated: selectedBroker === 'angel_one',
        live_data_capability: selectedBroker === 'angel_one' ? 'AVAILABLE' : 'AUTHENTICATION_REQUIRED',
        live_data_readiness: selectedBroker === 'angel_one' ? 'LIVE_DATA_READY' : 'NO_BROKER_SELECTED',
        market_session: 'REGULAR_MARKET_HOURS',
        active_live_source: selectedBroker === 'angel_one' ? 'ANGEL_ONE_WS' : null,
        live_available: selectedBroker === 'angel_one',
        freshness_state: selectedBroker === 'angel_one' ? 'LIVE' : 'UNAVAILABLE',
        latest_observation_timestamp: selectedBroker === 'angel_one' ? '2026-12-31T10:38:42Z' : null,
        exchange_session_date: '2026-12-28',
        unavailable_reason: selectedBroker ? null : 'No market-data broker selected.',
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
  };
}

describe('Chunk 5 Feature 1: Broker Status & Explicit Broker Selection', () => {
  beforeEach(() => {
    useBrokerStore.getState().reset();
    useAppStore.setState({ ownerAuthStatus: 'required' });
    useWorkspaceStore.setState({ activeTab: 'brokers', activeWorkspace: 'health', sidebarOpen: false });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('loads read-only broker status without auto-authenticating or auto-subscribing', async () => {
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async (url) => {
      if (url.includes('/api/brokers/status')) {
        return new Response(JSON.stringify(makeBrokerPayload(null)), { status: 200 });
      }
      if (url.includes('/api/brokers/symbol-coverage')) {
        return new Response(
          JSON.stringify({
            selected_broker: null,
            market_session: 'REGULAR_MARKET_HOURS',
            historical_eod_session: '2026-12-28',
            summary: { total: 0, live_ready: 0, waiting: 0, unsupported: 0, auth_required: 0, stale_or_unavailable: 0 },
            symbols: [],
            cross_broker_fallback_used: false,
            auto_broker_auth: false,
            read_only: true,
            order_execution_enabled: false,
          }),
          { status: 200 },
        );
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
      expect(screen.getAllByText('NO_BROKER_SELECTED').length).toBeGreaterThanOrEqual(1);
    });
    expect(screen.getAllByText('Order Execution: DISABLED (Read-Only)').length).toBeGreaterThanOrEqual(1);
    expect(
      screen.getByText('Historical fallback: PUBLIC_NSE_EOD (candidate_34 · 2026-12-28) — never labelled LIVE.'),
    ).toBeInTheDocument();
    expect(screen.getByText('READY_FOR_AUTHENTICATION')).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(
      fetchMock.mock.calls.every(([, init]) => !init?.method || init.method === 'GET'),
    ).toBe(true);

    // Owner auth required -> Disconnect / Authenticate buttons remain disabled
    expect(screen.getByRole('button', { name: 'Disconnect' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Authenticate Groww' })).toBeDisabled();
  });

  it('updates explicit market-data broker selection and triggers coverage sync', async () => {
    const calls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push(`${init?.method || 'GET'} ${url}`);
        if (url.includes('/api/brokers/status')) {
          return new Response(JSON.stringify(makeBrokerPayload(null)), { status: 200 });
        }
        if (url.includes('/api/brokers/preferences')) {
          return new Response(JSON.stringify(makeBrokerPayload('angel_one')), { status: 200 });
        }
        if (url.includes('/api/brokers/symbol-coverage')) {
          return new Response(
            JSON.stringify({
              selected_broker: 'angel_one',
              market_session: 'REGULAR_MARKET_HOURS',
              historical_eod_session: '2026-12-28',
              summary: { total: 5, live_ready: 5, waiting: 0, unsupported: 0, auth_required: 0, stale_or_unavailable: 0 },
              symbols: [],
              cross_broker_fallback_used: false,
              auto_broker_auth: false,
              read_only: true,
              order_execution_enabled: false,
            }),
            { status: 200 },
          );
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(
      <ThemeProvider>
        <App />
      </ThemeProvider>,
    );

    await waitFor(() => {
      expect(screen.getByLabelText('Select Market-Data Broker')).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText('Select Market-Data Broker'), {
      target: { value: 'angel_one' },
    });

    await waitFor(() => {
      expect(screen.getAllByText('LIVE_DATA_READY').length).toBeGreaterThanOrEqual(1);
    });
    expect(calls.some((c) => c.includes('POST /api/brokers/preferences'))).toBe(true);
    expect(calls.some((c) => c.includes('GET /api/brokers/symbol-coverage'))).toBe(true);
  });

  it('surfaces backend error state with retry without fabricating broker status', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ error: 'Backend down' }), { status: 503 })),
    );

    render(
      <ThemeProvider>
        <App />
      </ThemeProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole('alert')).toBeInTheDocument();
    });
    expect(screen.getByText('Backend down')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });
});
