import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { AdvanceDeclineRing } from '../features/market-intelligence/components/AdvanceDeclineRing';
import { MarketHeatmapPanel } from '../features/market-intelligence/components/MarketHeatmapPanel';
import { SectorIndicesPanel } from '../features/market-intelligence/components/SectorIndicesPanel';
import { TopMoversPanel } from '../features/market-intelligence/components/TopMoversPanel';
import type { MarketMoversPayload } from '../types';

function makeMovers(): MarketMoversPayload {
  return {
    data_status: 'HISTORICAL_EOD',
    source: 'PUBLIC_NSE_EOD',
    session_date: '2027-01-01',
    liquidity_threshold: 2_500_000,
    is_live: false,
    top_gainers: [
      { symbol: 'UEL', isin: 'INE1', close: 179.07, prev_close: 149.23, change_pts: 29.84, change_pct: 20.0, turnover: 50_000_000, session_date: '2027-01-01', source: 'PUBLIC_NSE_EOD', data_status: 'HISTORICAL_EOD' },
      { symbol: 'HIRECT', isin: 'INE2', close: 656.65, prev_close: 550.14, change_pts: 106.51, change_pct: 19.36, turnover: 40_000_000, session_date: '2027-01-01', source: 'PUBLIC_NSE_EOD', data_status: 'HISTORICAL_EOD' },
    ],
    top_losers: [
      { symbol: 'AONESTEELS', isin: 'INE3', close: 322.45, prev_close: 403.06, change_pts: -80.61, change_pct: -20.0, turnover: 35_000_000, session_date: '2027-01-01', source: 'PUBLIC_NSE_EOD', data_status: 'HISTORICAL_EOD' },
    ],
    heatmap_tiles: Array.from({ length: 24 }, (_, idx) => ({
      symbol: `STK${idx + 1}`,
      isin: `INEH${idx + 1}`,
      close: 100 + idx,
      prev_close: 100,
      change_pts: idx % 2 === 0 ? 2 : -1,
      change_pct: idx % 2 === 0 ? 2.0 : -1.0,
      turnover: (30 - idx) * 10_000_000,
      session_date: '2027-01-01',
      source: 'PUBLIC_NSE_EOD',
      data_status: 'HISTORICAL_EOD',
    })),
  };
}

describe('Phase 2B Market Intelligence Expansion', () => {
  it('reconciles Advance/Decline ring counts and handles unavailable state', () => {
    const { rerender } = render(
      <AdvanceDeclineRing
        overview={{
          advances: 1808,
          declines: 993,
          unchanged: 29,
          eligible_count: 2830,
          excluded_count: 90,
          advance_decline_ratio: 1.8207,
          pct_advancing: 63.89,
        }}
        sessionDate="2027-01-01"
      />,
    );
    expect(screen.getByText('63.9%')).toBeInTheDocument();
    expect(screen.getByText('1808')).toBeInTheDocument();
    expect(screen.getByText('993')).toBeInTheDocument();
    expect(screen.getByText('29')).toBeInTheDocument();
    expect(screen.getByText(/Eligible: 2830/)).toBeInTheDocument();
    expect(screen.getByText(/Excluded: 90/)).toBeInTheDocument();

    rerender(<AdvanceDeclineRing overview={null} />);
    expect(screen.getByText('Breadth unavailable')).toBeInTheDocument();
  });

  it('renders heatmap labeled TOP 24 BY TURNOVER · HISTORICAL EOD without market-cap/LIVE claims', () => {
    render(<MarketHeatmapPanel movers={makeMovers()} />);
    expect(screen.getByText('TOP 24 BY TURNOVER · HISTORICAL EOD')).toBeInTheDocument();
    expect(screen.getByText('STK1')).toBeInTheDocument();
    expect(screen.getByText('STK24')).toBeInTheDocument();
    expect(screen.queryByText('LIVE')).not.toBeInTheDocument();
    expect(screen.getByText(/not market-cap or sector grouped/i)).toBeInTheDocument();
  });

  it('renders gainers and losers in API order with visible ₹25 lakh liquidity filter', () => {
    render(<TopMoversPanel movers={makeMovers()} />);
    expect(screen.getByText('Top 5 Gainers')).toBeInTheDocument();
    expect(screen.getByText('Top 5 Losers')).toBeInTheDocument();
    expect(screen.getByText(/Minimum ₹25 lakh turnover/)).toBeInTheDocument();
    expect(screen.getByText('UEL')).toBeInTheDocument();
    expect(screen.getByText('AONESTEELS')).toBeInTheDocument();
    expect(screen.queryByText('LIVE')).not.toBeInTheDocument();
  });

  it('renders sector rows and marks missing sectors UNAVAILABLE', () => {
    render(
      <SectorIndicesPanel
        indices={[
          { symbol: 'NIFTY IT', index_name: 'Nifty IT', value: 31888.05, change_pts: -209.0, change_pct: -0.65, session_date: '2027-01-01', data_status: 'HISTORICAL_EOD' },
          { symbol: 'NIFTY AUTO', index_name: 'Nifty Auto', value: 28273.25, change_pts: 143.6, change_pct: 0.51, session_date: '2027-01-01', data_status: 'HISTORICAL_EOD' },
        ]}
      />,
    );
    expect(screen.getByText('Nifty IT')).toBeInTheDocument();
    expect(screen.getByText('31,888.05')).toBeInTheDocument();
    expect(screen.getByText('Nifty Auto')).toBeInTheDocument();
    // Missing Pharma, FMCG, Metal -> explicit UNAVAILABLE
    expect(screen.getAllByText('UNAVAILABLE').length).toBeGreaterThanOrEqual(3);
  });
});
