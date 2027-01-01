import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { EquityRecommendationsPanel } from '../features/trade-recommendations/components/EquityRecommendationsPanel';
import type { EquityRecommendationsPayload } from '../features/trade-recommendations/types/recommendations';

function makePayload(overrides: Partial<EquityRecommendationsPayload> = {}): EquityRecommendationsPayload {
  return {
    status: 'AVAILABLE',
    archive_source: 'candidate_34',
    data_source: 'PUBLIC_NSE_EOD',
    data_freshness: 'HISTORICAL_EOD',
    session_date: '2027-01-01',
    market_regime: 'DOWNTREND',
    decision_counts: { BUY: 0, WATCH: 76, NO_TRADE: 95, INSUFFICIENT_HISTORY: 3, UNAVAILABLE: 1 },
    buy_candidates: [],
    watch_candidates: [],
    rejected_samples: [],
    order_execution_enabled: false,
    ...overrides,
  };
}

describe('Dynamic walk-forward validation metadata', () => {
  it('renders dynamic walk-forward provenance and archive count distinctly', () => {
    render(
      <EquityRecommendationsPanel
        payload={makePayload({
          universe_summary: {
            coverage: {
              session_count: 38,
              earliest_session: '2026-11-08',
              latest_session: '2027-01-01',
            },
          },
          historical_validation: {
            status: 'AVAILABLE',
            resolved_trades: 297,
            win_rate_pct: 37.37,
            avg_net_return_pct: -1.6,
            profit_factor: 0.49,
            max_drawdown_pct: 99.57,
            archive_provenance: {
              session_count: 35,
              earliest_session: '2026-11-08',
              latest_session: '2026-12-29',
            },
          },
        })}
        includeWalkforward={true}
        onRunWalkforward={vi.fn()}
        selectedSymbol={null}
        onSelectSymbol={vi.fn()}
      />,
    );

    expect(screen.getByText(/Walk-forward evaluated 35 sessions through 2026-12-29/)).toBeInTheDocument();
    expect(screen.getByText(/Archive available: 38 sessions through 2027-01-01/)).toBeInTheDocument();
    expect(screen.queryByText(/36 sessions through 2026-12-28/)).not.toBeInTheDocument();
  });

  it('shows explicit Validation metadata unavailable when metadata is absent', () => {
    render(
      <EquityRecommendationsPanel
        payload={makePayload({ universe_summary: null, historical_validation: null })}
        includeWalkforward={false}
        onRunWalkforward={vi.fn()}
        selectedSymbol={null}
        onSelectSymbol={vi.fn()}
      />,
    );

    expect(screen.getByText(/Validation metadata unavailable\./)).toBeInTheDocument();
    expect(screen.queryByText(/36 sessions through 2026-12-28/)).not.toBeInTheDocument();
  });
});
