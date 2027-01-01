import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppLayout } from '../components/layout/AppLayout';
import { ThemeProvider } from '../app/providers/ThemeProvider';
import { useAppStore } from '../stores/useAppStore';
import { useWorkspaceStore } from '../stores/useWorkspaceStore';

describe('GlobalMarketHeader (Persistent Trading Terminal)', () => {
  beforeEach(() => {
    useAppStore.setState({
      scan: null,
      scanStatus: 'idle',
      scanError: null,
    });
    useWorkspaceStore.setState({ activeTab: 'scanner', activeWorkspace: 'research', sidebarOpen: false });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders all 5 indices with honest status labels, never labels snapshot as LIVE, and handles missing values', async () => {
    const fetchMock = vi.fn(async () =>
      new Response(
        JSON.stringify({
          data_status: 'UNAVAILABLE',
          data_source: 'WEBSOCKET_V2',
          engine_status: 'UNAVAILABLE',
          signals: {},
          top_movers: [],
          top_swing_setups: [],
          top_options_setups: [],
          avoid_or_vetoed: [],
          all_watchlist_stocks: [],
          failure_reasons: [],
          warnings: [],
          server_time: '2027-01-01T14:00:00+00:00',
          indices: [
            {
              symbol: 'NIFTY 50',
              value: 25275.5,
              change_pts: -34.4,
              change_pct: -0.14,
              data_status: 'LAST_RECEIVED',
              data_source: 'WEBSOCKET_V2',
              exchange_timestamp_utc: '2027-01-01T10:38:11+00:00',
              is_live: false,
            },
            {
              symbol: 'BANKNIFTY',
              value: 62838.0,
              data_status: 'HISTORICAL_EOD',
              data_source: 'PUBLIC_NSE_EOD',
              exchange_timestamp_utc: '2027-01-01T10:00:00+00:00',
              is_live: false,
            },
            {
              symbol: 'FINNIFTY',
              value: 28169.05,
              change_pts: 46.95,
              change_pct: 0.17,
              data_status: 'LIVE',
              freshness_status: 'LIVE',
              data_source: 'WEBSOCKET_V2',
              exchange_timestamp_utc: '2027-01-01T10:38:11+00:00',
              is_live: true,
            },
            // MIDCPNIFTY omitted -> UNAVAILABLE
            {
              symbol: 'INDIA VIX',
              value: null,
              data_source: 'WEBSOCKET_V2',
              is_live: false,
            },
          ],
        }),
        { status: 200 },
      ),
    );
    vi.stubGlobal('fetch', fetchMock);

    render(
      <ThemeProvider>
        <AppLayout>
          <div>Child Page</div>
        </AppLayout>
      </ThemeProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText('25,275.5')).toBeInTheDocument();
    });

    // Exactly one persistent header instance
    expect(screen.getAllByLabelText('Global Market Header').length).toBe(1);

    // All 5 labels present
    expect(screen.getByText('NIFTY 50')).toBeInTheDocument();
    expect(screen.getByText('BANK NIFTY')).toBeInTheDocument();
    expect(screen.getByText('FINNIFTY')).toBeInTheDocument();
    expect(screen.getByText('MIDCPNIFTY')).toBeInTheDocument();
    expect(screen.getByText('INDIA VIX')).toBeInTheDocument();

    // Honest status badges
    expect(screen.getByText('LAST SNAPSHOT')).toBeInTheDocument();
    expect(screen.getByText('HISTORICAL EOD')).toBeInTheDocument();
    expect(screen.getByText('LIVE')).toBeInTheDocument();
    expect(screen.getAllByText('UNAVAILABLE').length).toBeGreaterThanOrEqual(2);

    // Missing change not fabricated
    expect(screen.getAllByText('Chg: --').length).toBeGreaterThanOrEqual(3);

    // Clicking an index navigates to Market Intelligence
    fireEvent.click(screen.getByText('NIFTY 50'));
    expect(useWorkspaceStore.getState().activeTab).toBe('intelligence');

    // Only one /api/scan fetch occurred
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
