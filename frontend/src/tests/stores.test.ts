import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useBrokerStore } from '../features/brokers/stores/useBrokerStore';
import { useAppStore } from '../stores/useAppStore';
import { useUserPreferencesStore } from '../stores/useUserPreferencesStore';

describe('TradeLens Zustand Stores (Chunk 2)', () => {
  beforeEach(() => {
    window.localStorage.clear();
    useBrokerStore.getState().reset();
    useAppStore.setState({
      health: null,
      healthStatus: 'idle',
      healthError: null,
      scan: null,
      scanStatus: 'idle',
      scanError: null,
      ownerAuthStatus: 'required',
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('persists only non-sensitive UI preferences and enforces read-only app state', () => {
    expect(useAppStore.getState().orderExecutionEnabled).toBe(false);
    useUserPreferencesStore.getState().setTheme('light');
    useUserPreferencesStore.getState().setUxMode('advanced');

    expect(window.localStorage.getItem('tradelens_theme')).toBe('light');
    expect(window.localStorage.getItem('tradelens_ux_mode')).toBe('advanced');
    expect(window.localStorage.length).toBe(2);
  });

  it('syncs symbol coverage after successful market_data preference change and handles failures/races', async () => {
    const calls: string[] = [];
    let covMode: 'ok' | 'fail' | 'race' = 'ok';
    const deferred: Array<() => void> = [];

    const makeStatus = (brokerId: string | null) => ({
      order_execution_enabled: false,
      read_only: true,
      providers: [],
      preferences: { market_data: brokerId },
      market_data_routing: {
        status: {
          selected_broker: brokerId,
          authenticated: brokerId === 'angel_one',
          live_data_capability: 'AVAILABLE',
          market_session: 'REGULAR_MARKET_HOURS',
          active_live_source: null,
          live_available: false,
          freshness_state: 'UNAVAILABLE',
          latest_observation_timestamp: null,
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
    });

    const makeCov = (brokerId: string | null, liveReady: number) => ({
      selected_broker: brokerId,
      market_session: 'REGULAR_MARKET_HOURS',
      historical_eod_session: '2026-12-28',
      summary: { total: 1, live_ready: liveReady, waiting: 0, unsupported: 0, auth_required: 0, stale_or_unavailable: 1 - liveReady },
      symbols: [],
      cross_broker_fallback_used: false,
      auto_broker_auth: false,
      read_only: true,
      order_execution_enabled: false,
    });

    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push(`${init?.method || 'GET'} ${url}`);
        if (url.includes('/api/brokers/preferences')) {
          const body = JSON.parse(String(init?.body || '{}')) as { provider_id?: string | null };
          if (body.provider_id === 'invalid_broker') {
            return new Response(JSON.stringify({ error: 'Invalid broker' }), { status: 400 });
          }
          return new Response(JSON.stringify(makeStatus(body.provider_id ?? null)), { status: 200 });
        }
        if (url.includes('/api/brokers/symbol-coverage')) {
          if (covMode === 'fail') {
            return new Response(JSON.stringify({ error: 'Coverage unavailable' }), { status: 500 });
          }
          if (covMode === 'race' && calls.filter((c) => c.includes('symbol-coverage')).length === 1) {
            return await new Promise<Response>((resolve) => {
              deferred.push(() => resolve(new Response(JSON.stringify(makeCov('groww', 0)), { status: 200 })));
            });
          }
          return new Response(JSON.stringify(makeCov('angel_one', 1)), { status: 200 });
        }
        throw new Error(`Unexpected URL: ${url}`);
      }),
    );

    // 1. Successful preference update -> triggers symbol-coverage GET
    const ok = await useBrokerStore.getState().updateBrokerPreference('market_data', 'angel_one');
    expect(ok).toBe(true);
    expect(calls.some((c) => c.includes('/api/brokers/symbol-coverage'))).toBe(true);
    expect(useBrokerStore.getState().coveragePayload?.selected_broker).toBe('angel_one');
    expect(useBrokerStore.getState().coveragePayload?.summary.live_ready).toBe(1);

    // 2. Failed preference update -> preserves angel_one and does NOT call symbol-coverage
    calls.length = 0;
    const bad = await useBrokerStore.getState().updateBrokerPreference('market_data', 'invalid_broker');
    expect(bad).toBe(false);
    expect(calls).toHaveLength(1);
    expect(useBrokerStore.getState().statusPayload?.preferences.market_data).toBe('angel_one');

    // 3. Failed coverage refresh -> preserves confirmed groww selection and clears mismatched coverage
    calls.length = 0;
    covMode = 'fail';
    await useBrokerStore.getState().updateBrokerPreference('market_data', 'groww');
    expect(useBrokerStore.getState().statusPayload?.preferences.market_data).toBe('groww');
    expect(useBrokerStore.getState().coverageError).toBe('Coverage unavailable');
    expect(useBrokerStore.getState().coveragePayload).toBeNull();

    // 4. Overlapping coverage race -> stale groww coverage cannot overwrite angel_one
    calls.length = 0;
    covMode = 'race';
    const p1 = useBrokerStore.getState().updateBrokerPreference('market_data', 'groww');
    await new Promise((r) => setTimeout(r, 10));
    const p2 = useBrokerStore.getState().updateBrokerPreference('market_data', 'angel_one');
    await p2;
    while (deferred.length > 0) deferred.shift()?.();
    await p1;
    expect(useBrokerStore.getState().coveragePayload?.selected_broker).toBe('angel_one');
    expect(useBrokerStore.getState().coveragePayload?.summary.live_ready).toBe(1);
  });
});
