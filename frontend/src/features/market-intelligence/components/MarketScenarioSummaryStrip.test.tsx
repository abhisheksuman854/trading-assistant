import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { useWorkspaceStore } from '../../../stores/useWorkspaceStore';
import { MarketScenarioSummaryStrip } from './MarketScenarioSummaryStrip';

describe('MarketScenarioSummaryStrip', () => {
  it('renders valid regime, source, horizon readiness, and navigates to shortlist', () => {
    useWorkspaceStore.setState({ activeTab: 'intelligence' });

    render(
      <MarketScenarioSummaryStrip
        data={{
          status: 'AVAILABLE',
          data_source: 'PUBLIC_NSE_EOD',
          data_freshness: 'HISTORICAL_EOD',
          session_date: '2027-01-01',
          market_regime: 'DOWNTREND',
          market_scenario: {
            scenario_regime: 'DOWNTREND',
            session_date: '2027-01-01',
            data_source: 'PUBLIC_NSE_EOD',
            data_freshness: 'HISTORICAL_EOD',
            is_live: false,
            summary: 'Market is in a DOWNTREND. Bullish BUY setups are paused (WAIT).',
          },
          horizon_capabilities: {
            INTRADAY: { status: 'UNAVAILABLE' },
            SWING: { status: 'PARTIALLY_AVAILABLE' },
            POSITIONAL: { status: 'INSUFFICIENT_HISTORY' },
          },
          order_execution_enabled: false,
        }}
      />,
    );

    expect(screen.getByLabelText('Market Scenario Summary')).toBeInTheDocument();
    expect(screen.getByText('DOWNTREND')).toBeInTheDocument();
    expect(screen.getByText(/PUBLIC_NSE_EOD/)).toBeInTheDocument();
    expect(screen.getByText('Intraday: UNAVAILABLE')).toBeInTheDocument();
    expect(screen.getByText('Swing: PARTIALLY_AVAILABLE')).toBeInTheDocument();
    expect(screen.getByText('Positional: INSUFFICIENT_HISTORY')).toBeInTheDocument();
    expect(screen.getByText(/Bullish BUY setups are paused/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /View Shortlisted Trades/i }));
    expect(useWorkspaceStore.getState().activeTab).toBe('shortlist');
  });

  it('renders explicit UNAVAILABLE state without implying negative market signal', () => {
    render(<MarketScenarioSummaryStrip data={null} />);

    expect(screen.getByText('UNAVAILABLE')).toBeInTheDocument();
    expect(screen.getByText(/not a negative market signal/i)).toBeInTheDocument();
  });
});
