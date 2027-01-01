import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { IndexOverviewPanel } from '../features/market-intelligence/components/IndexOverviewPanel';
import { MarketPulseSummary } from '../features/market-intelligence/components/MarketPulseSummary';
import { TopWatchCandidates } from '../features/market-intelligence/components/TopWatchCandidates';
import type { EquityRecommendationItem, EquityRecommendationsResponse } from '../types';

function makeWatch(symbol: string, rank: number, overrides: Partial<EquityRecommendationItem> = {}): EquityRecommendationItem {
  return {
    symbol,
    decision: 'WATCH',
    last_eod_close: 100 + rank,
    daily_change_pct: 1.5,
    explanation: `${symbol} waiting for regime confirmation.`,
    entry_condition: 'NIFTY 50 shifts to UPTREND or RANGE',
    invalidation_condition: `Close below ₹${90 + rank}`,
    missing_evidence: ['FO_OI_UNAVAILABLE'],
    opportunity_ranking: { rank },
    ...overrides,
  };
}

function makeRecResponse(overrides: Partial<EquityRecommendationsResponse> = {}): EquityRecommendationsResponse {
  return {
    status: 'AVAILABLE',
    archive_source: 'candidate_34',
    data_source: 'PUBLIC_NSE_EOD',
    data_freshness: 'HISTORICAL_EOD',
    session_date: '2026-12-31',
    market_regime: 'DOWNTREND',
    no_actionable_reason: '0 BUY recommendations today: NIFTY 50 regime is DOWNTREND.',
    decision_counts: {
      BUY: 0,
      WATCH: 7,
      NO_TRADE: 92,
      INSUFFICIENT_HISTORY: 1,
      UNAVAILABLE: 3,
    },
    buy_candidates: [],
    watch_candidates: [
      makeWatch('KLBRENG-B', 1),
      makeWatch('NELCAST', 2),
      makeWatch('NRL', 3),
      makeWatch('BLACKBUCK', 4),
      makeWatch('TORNTPOWER', 5),
      makeWatch('SIXTHCO', 6),
      makeWatch('SEVENTHCO', 7),
    ],
    order_execution_enabled: false,
    ...overrides,
  };
}

describe('Market Pulse & Opportunities Summary', () => {
  it('renders market regime and exact recommendation counts from API', () => {
    render(<MarketPulseSummary data={makeRecResponse()} error={null} loading={false} />);

    expect(screen.getByText('Regime: DOWNTREND')).toBeInTheDocument();
    expect(screen.getByText('0')).toBeInTheDocument();
    expect(screen.getByText('7')).toBeInTheDocument();
    expect(screen.getByText('92')).toBeInTheDocument();
    expect(screen.getByText('1')).toBeInTheDocument();
    expect(screen.getByText('3')).toBeInTheDocument();
    expect(screen.getByText(/0 BUY recommendations today/)).toBeInTheDocument();
  });

  it('shows top 5 WATCH candidates in backend order with explicit NOT BUY heading when BUY is zero', () => {
    render(<TopWatchCandidates data={makeRecResponse()} error={null} />);

    expect(screen.getByText('WATCHLIST — NOT BUY RECOMMENDATIONS')).toBeInTheDocument();
    expect(screen.getByText('KLBRENG-B')).toBeInTheDocument();
    expect(screen.getByText('NELCAST')).toBeInTheDocument();
    expect(screen.getByText('NRL')).toBeInTheDocument();
    expect(screen.getByText('BLACKBUCK')).toBeInTheDocument();
    expect(screen.getByText('TORNTPOWER')).toBeInTheDocument();
    expect(screen.queryByText('SIXTHCO')).not.toBeInTheDocument();
    expect(screen.queryByText('SEVENTHCO')).not.toBeInTheDocument();
    expect(screen.getAllByText('WATCH').length).toBe(5);
    expect(screen.queryByLabelText('BUY Candidates')).not.toBeInTheDocument();
  });

  it('handles fewer than 5 WATCH candidates and zero WATCH candidates cleanly', () => {
    const { rerender } = render(
      <TopWatchCandidates
        data={makeRecResponse({
          decision_counts: { BUY: 0, WATCH: 2, NO_TRADE: 10, INSUFFICIENT_HISTORY: 0, UNAVAILABLE: 0 },
          watch_candidates: [makeWatch('ALPHA', 1), makeWatch('BETA', 2)],
        })}
        error={null}
      />,
    );
    expect(screen.getByText('ALPHA')).toBeInTheDocument();
    expect(screen.getByText('BETA')).toBeInTheDocument();
    expect(screen.getAllByText('WATCH').length).toBe(2);

    rerender(
      <TopWatchCandidates
        data={makeRecResponse({
          decision_counts: { BUY: 0, WATCH: 0, NO_TRADE: 10, INSUFFICIENT_HISTORY: 0, UNAVAILABLE: 0 },
          watch_candidates: [],
        })}
        error={null}
      />,
    );
    expect(screen.getByText('No WATCH or BUY candidates available')).toBeInTheDocument();
  });

  it('keeps BUY candidates separate from WATCH when BUY > 0 and never promotes WATCH to BUY', () => {
    render(
      <TopWatchCandidates
        data={makeRecResponse({
          market_regime: 'UPTREND',
          decision_counts: { BUY: 1, WATCH: 1, NO_TRADE: 5, INSUFFICIENT_HISTORY: 0, UNAVAILABLE: 0 },
          buy_candidates: [makeWatch('LEADER', 1, { decision: 'BUY' })],
          watch_candidates: [makeWatch('RUNNERUP', 2, { decision: 'WATCH' })],
        })}
        error={null}
      />,
    );
    expect(screen.getByLabelText('BUY Candidates')).toHaveTextContent('LEADER');
    expect(screen.getByLabelText('WATCH Candidates')).toHaveTextContent('RUNNERUP');
  });

  it('renders explicit UNAVAILABLE state without fabricating counts on API failure', () => {
    render(<MarketPulseSummary data={null} error="HTTP 503" loading={false} />);

    expect(screen.getByText('Recommendation summary unavailable')).toBeInTheDocument();
    expect(screen.queryByText('Regime: DOWNTREND')).not.toBeInTheDocument();
    expect(screen.queryByText('92')).not.toBeInTheDocument();
  });

  it('displays distinct source/timestamp labels for EOD vs last-snapshot indices and never labels historical as LIVE', () => {
    render(
      <IndexOverviewPanel
        resolution={{
          requestedMode: 'HISTORICAL_EOD',
          activeSource: 'HISTORICAL_EOD',
          liveReady: false,
          historicalAvailable: true,
          reason: 'Market closed; showing historical EOD.',
        }}
        routingStatus={null}
        scanData={{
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
          server_time: '2027-01-01T12:18:00+00:00',
          indices: [
            {
              symbol: 'FINNIFTY',
              value: 28169.05,
              previous_close: 28216.0,
              change_pts: -46.95,
              change_pct: -0.17,
              data_source: 'WEBSOCKET_V2',
              exchange_timestamp_utc: '2027-01-01T10:38:11+00:00',
              is_live: true, // must NOT render as LIVE in HISTORICAL_EOD mode
            },
            {
              symbol: 'INDIA VIX',
              value: 13.28,
              data_source: 'WEBSOCKET_V2',
              exchange_timestamp_utc: '2027-01-01T10:39:00+00:00',
              is_live: false,
            },
            // MIDCPNIFTY intentionally omitted -> must render UNAVAILABLE
          ],
        }}
        intelligenceData={{
          status: 'AVAILABLE',
          archive_source: 'candidate_34',
          session_date: '2026-12-31',
          market_overview: {
            index_snapshot: {
              'Nifty 50': { close: 25309.9, open: 25113.45, high: 25309.9, low: 25045.1 },
              'Nifty Bank': { close: 62959.55, open: 62587.75, high: 62959.55, low: 62260.05 },
            },
          },
        }}
      />,
    );

    expect(screen.getByText('NIFTY 50 · HISTORICAL EOD')).toBeInTheDocument();
    expect(screen.getByText('NIFTY BANK · HISTORICAL EOD')).toBeInTheDocument();
    expect(screen.getAllByText(/Change: UNAVAILABLE/).length).toBe(2);
    expect(screen.getByText('FINNIFTY · LAST SNAPSHOT — MARKET CLOSED')).toBeInTheDocument();
    expect(screen.getByText('INDIA VIX · LAST SNAPSHOT — MARKET CLOSED')).toBeInTheDocument();
    expect(screen.getByText('MIDCPNIFTY · UNAVAILABLE')).toBeInTheDocument();
    expect(screen.queryByText(/FINNIFTY · LIVE/)).not.toBeInTheDocument();
  });
});
