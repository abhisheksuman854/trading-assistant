import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { App } from '../../app/App';
import { ThemeProvider } from '../../app/providers/ThemeProvider';
import { useBrokerStore } from '../brokers/stores/useBrokerStore';
import { useWorkspaceStore } from '../../stores/useWorkspaceStore';
import { TopShortlistedTradesPage } from './components/TopShortlistedTradesPage';
import { VetoedGatekeeperPage } from './components/VetoedGatekeeperPage';

function makeNiftyPayload() {
  return {
    instrument: 'NIFTY 50',
    exchange: 'NSE',
    horizon_filter: 'ALL',
    market_regime: 'DOWNTREND',
    intraday_suitable: false,
    swing_suitable: true,
    recommendations: [
      {
        horizon: 'SWING',
        decision: 'WATCH',
        market_regime: 'DOWNTREND',
        data_freshness: 'HISTORICAL_EOD',
        source_provenance: 'PUBLIC_NSE_EOD_CANDIDATE_34',
        closed_candles_used: 36,
        latest_timestamp: '2026-12-28',
        entry_condition: 'Wait for daily close below 20D EMA (25572.84).',
        invalidation_condition: 'Regime flip away from DOWNTREND.',
        structural_levels: { support: 25163.55, pivot: 25343.22, resistance: 26150.55 },
        known_limitations: ['Only 36 daily sessions available; EMA50 and EMA200 are INSUFFICIENT_HISTORY.'],
        qualification_explanation: 'WATCH (Swing): Causal regime is DOWNTREND.',
        technical_reasons: ['Close 25390.65 vs 20D EMA 25572.84 (below).'],
      },
      {
        horizon: 'INTRADAY',
        decision: 'NO_TRADE',
        market_regime: 'DOWNTREND',
        data_freshness: 'UNAVAILABLE',
        source_provenance: 'PERSISTED_WS_V2',
        closed_candles_used: 79,
        latest_timestamp: '2026-12-31T10:10:00+05:30',
        entry_condition: 'NO_TRADE — Requires active NSE regular session with LIVE WebSocket candles.',
        invalidation_condition: null,
        missing_evidence: ['NOT_LIVE_DATA (UNAVAILABLE)'],
        qualification_explanation: 'NO_TRADE (Intraday): Market is not LIVE.',
      },
    ],
    order_execution_enabled: false,
  };
}

function makeEquityPayload() {
  return {
    status: 'AVAILABLE',
    archive_source: 'candidate_34',
    data_source: 'PUBLIC_NSE_EOD',
    data_freshness: 'HISTORICAL_EOD',
    session_date: '2026-12-28',
    market_regime: 'DOWNTREND',
    decision_counts: { BUY: 1, WATCH: 1, NO_TRADE: 1 },
    no_actionable_reason: '0 BUY recommendations today: NIFTY 50 causal regime is DOWNTREND.',
    buy_candidates: [
      {
        symbol: 'BUYTEST',
        exchange: 'NSE',
        decision: 'BUY',
        data_freshness: 'HISTORICAL_EOD',
        data_source: 'PUBLIC_NSE_EOD',
        observation_date: '2026-12-28',
        last_eod_close: 1250.0,
        qualification_reasons: ['Confirmed 20D breakout'],
        explanation: 'BUY (Research Signal, Historical EOD): BUYTEST confirmed breakout.',
        opportunity_ranking: {
          ranking_score: 88.2,
          rank: 1,
          priority_group: 'Top Opportunities',
          lifecycle_state: 'CONFIRMED',
        },
        setup_progression: { progression_state: 'IMPROVING' },
        decision_timing: {
          swing: {
            next_upgrade_requirements: [],
            invalidation_conditions: ['Close below 1180'],
          },
        },
      },
    ],
    watch_candidates: [
      {
        symbol: 'FINEORG',
        exchange: 'NSE',
        decision: 'WATCH',
        data_freshness: 'HISTORICAL_EOD',
        data_source: 'PUBLIC_NSE_EOD',
        observation_date: '2026-12-28',
        last_eod_close: 7624.5,
        qualification_reasons: ['Close ₹7,624.50 above 20-day SMA'],
        missing_evidence: ['INSUFFICIENT_50D_HISTORY'],
        explanation: 'WATCH (Counter-Trend): FINEORG shows a confirmed 20D breakout.',
        opportunity_ranking: {
          ranking_score: 79.4,
          rank: 2,
          priority_group: 'Developing Opportunities',
          lifecycle_state: 'DEVELOPING',
        },
        setup_progression: { progression_state: 'IMPROVING' },
        decision_timing: {
          swing: {
            blocking_conditions: ['Broader NIFTY 50 market regime (DOWNTREND) does not support swing entries.'],
            next_upgrade_requirements: ['NIFTY 50 regime shifts out of DOWNTREND'],
            invalidation_conditions: ['Close below 20D SMA'],
          },
        },
      },
    ],
    rejected_samples: [
      {
        symbol: 'DIFFNKG',
        exchange: 'NSE',
        decision: 'NO_TRADE',
        data_freshness: 'HISTORICAL_EOD',
        data_source: 'PUBLIC_NSE_EOD',
        observation_date: '2026-12-28',
        last_eod_close: 499.25,
        rejection_reasons: ['Momentum softened below threshold'],
        risk_flags: ['REGIME_CONFLICT'],
        missing_evidence: ['FO_OI_UNAVAILABLE'],
        explanation: 'NO_TRADE: DIFFNKG does not meet breakout and risk-quality thresholds.',
        opportunity_ranking: {
          ranking_score: 37.07,
          rank: 74,
          priority_group: 'Avoid / Invalidated',
          lifecycle_state: 'INVALIDATED',
        },
        setup_progression: { progression_state: 'DETERIORATING' },
        decision_timing: {
          swing: {
            blocking_conditions: ['Recent momentum or price structure has softened.'],
          },
        },
      },
    ],
    order_execution_enabled: false,
  };
}

function makeBrokerStatus() {
  return {
    order_execution_enabled: false,
    read_only: true,
    preferences: { market_data: null },
    providers: [],
    market_data_routing: {
      status: {
        selected_broker: null,
        authenticated: false,
        live_data_capability: 'UNAVAILABLE',
        live_data_readiness: 'NO_BROKER_SELECTED',
        market_session: 'MARKET_CLOSED',
        active_live_source: null,
        live_available: false,
        freshness_state: 'UNAVAILABLE',
        latest_observation_timestamp: null,
        exchange_session_date: '2026-12-28',
        unavailable_reason: 'No broker selected.',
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

describe('Chunk 5 Feature 5: Trade Recommendations & Vetoed Gatekeeper', () => {
  beforeEach(() => {
    useBrokerStore.getState().reset();
    useWorkspaceStore.setState({
      activeWorkspace: 'opportunities',
      activeTab: 'shortlist',
      workspaceMode: 'AUTO',
      sidebarOpen: false,
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders NIFTY Intraday gate, NIFTY Swing historical provenance, and Equity BUY/WATCH/NO_TRADE', async () => {
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async (url) => {
      if (url.includes('/api/brokers/status')) {
        return new Response(JSON.stringify(makeBrokerStatus()), { status: 200 });
      }
      if (url.includes('/api/recommendations/nifty')) {
        return new Response(JSON.stringify(makeNiftyPayload()), { status: 200 });
      }
      if (url.includes('/api/recommendations/equities')) {
        return new Response(JSON.stringify(makeEquityPayload()), { status: 200 });
      }
      throw new Error(`Unexpected call: ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<TopShortlistedTradesPage />);

    await waitFor(() => {
      expect(screen.getByText('NIFTY 50 — Intraday')).toBeInTheDocument();
    });

    expect(screen.getByText('NIFTY 50 — Swing (Historical EOD)')).toBeInTheDocument();
    expect(screen.getByText('LIVE GATE INACTIVE')).toBeInTheDocument();
    expect(screen.getByText(/PUBLIC_NSE_EOD_CANDIDATE_34/)).toBeInTheDocument();

    expect(screen.getByText('BUYTEST')).toBeInTheDocument();
    expect(screen.getByText('FINEORG')).toBeInTheDocument();
    expect(screen.getByText('DIFFNKG')).toBeInTheDocument();

    // Open detail panel for FINEORG and verify no fabricated SL/Target and Beginner WATCH sections
    const inspectBtns = screen.getAllByRole('button', { name: 'Inspect Details' });
    fireEvent.click(inspectBtns[1]!);
    expect(screen.getByLabelText('Recommendation details for FINEORG')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: 'Why This Trade?' }));
    expect(screen.getByRole('heading', { name: 'Why This Trade?' })).toBeInTheDocument();
    expect(screen.getByText('In Simple Words:')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: 'Trade Setup' }));
    expect(screen.getByText('Entry Trigger')).toBeInTheDocument();
    expect(screen.getByText('Invalidation')).toBeInTheDocument();
    expect(screen.getByText('Stop Loss')).toBeInTheDocument();
    expect(screen.getByText('Target')).toBeInTheDocument();
    expect(screen.getByText('Risk / Reward')).toBeInTheDocument();
    expect(screen.getByText(/Data reference:/)).toBeInTheDocument();
    expect(
      screen.getByText(/Risk\/reward cannot be calculated without valid entry, stop-loss, and target prices/i),
    ).toBeInTheDocument();

    // Verify no broker auth or subscriptions triggered
    const urls = fetchMock.mock.calls.map(([u]) => u);
    expect(urls.some((u) => u.includes('/authenticate'))).toBe(false);
    expect(urls.some((u) => u.includes('/subscriptions'))).toBe(false);
  });

  it('renders Vetoed Gatekeeper with scan vetoes, rejected equities, and regime/intraday gates', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/scan')) {
          return new Response(
            JSON.stringify({
              data_status: 'HISTORICAL_EOD',
              data_source: 'PUBLIC_NSE_EOD',
              engine_status: 'OK',
              indices: [],
              signals: {},
              top_movers: [],
              top_swing_setups: [],
              top_options_setups: [],
              avoid_or_vetoed: [
                {
                  symbol: 'VETOEDSYM',
                  name: 'Vetoed Corp',
                  veto_reasons: ['Circuit limit / abnormal spread'],
                },
              ],
              all_watchlist_stocks: [],
              failure_reasons: [],
              warnings: [],
              server_time: '2026-12-31T12:00:00Z',
            }),
            { status: 200 },
          );
        }
        if (url.includes('/api/recommendations/equities')) {
          return new Response(JSON.stringify(makeEquityPayload()), { status: 200 });
        }
        if (url.includes('/api/recommendations/nifty')) {
          return new Response(JSON.stringify(makeNiftyPayload()), { status: 200 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<VetoedGatekeeperPage />);

    await waitFor(() => {
      expect(screen.getByText('VETOEDSYM')).toBeInTheDocument();
    });
    expect(screen.getByText('Circuit limit / abnormal spread')).toBeInTheDocument();
    expect(screen.getByText('DIFFNKG')).toBeInTheDocument();
    expect(screen.getByText(/Momentum softened below threshold/)).toBeInTheDocument();
    expect(screen.getByText(/Regime Gate:/)).toBeInTheDocument();
    expect(screen.getByText(/Intraday Readiness Gate:/)).toBeInTheDocument();
  });

  it('displays loading, error, and retry states and supports App navigation between shortlist and vetoed', async () => {
    let failFirst = true;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (failFirst) {
          return new Response(JSON.stringify({ error: 'Recommendations unavailable' }), { status: 503 });
        }
        if (url.includes('/api/brokers/status')) {
          return new Response(JSON.stringify(makeBrokerStatus()), { status: 200 });
        }
        if (url.includes('/api/recommendations/nifty')) {
          return new Response(JSON.stringify(makeNiftyPayload()), { status: 200 });
        }
        if (url.includes('/api/recommendations/equities')) {
          return new Response(JSON.stringify(makeEquityPayload()), { status: 200 });
        }
        if (url.includes('/api/scan')) {
          return new Response(JSON.stringify({ avoid_or_vetoed: [] }), { status: 200 });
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
      expect(screen.getByRole('alert')).toBeInTheDocument();
    });
    expect(screen.getByText('Recommendations unavailable')).toBeInTheDocument();

    failFirst = false;
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    await waitFor(() => {
      expect(screen.getByText('NIFTY 50 — Intraday')).toBeInTheDocument();
    });

    // Navigate to Vetoed Gatekeeper
    fireEvent.click(screen.getByRole('button', { name: 'Vetoed Gatekeeper' }));
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Vetoed Gatekeeper' })).toBeInTheDocument();
    });
  });

  it('renders Broad-Market Context and delivery quality status without claiming confirmation', async () => {
    const eqPayload = {
      ...makeEquityPayload(),
      market_context: {
        market_regime: 'DOWNTREND',
        breadth_regime: 'WEAK_RISK_OFF_BREADTH',
        pct_above_20_sma: 22.81,
        advance_decline_ratio: 1.82,
        provenance: 'CALCULATED',
        session_date: '2027-01-01',
        data_status: 'HISTORICAL_EOD',
        summary:
          'Market participation is weak despite positive daily advances. This setup faces an unfavourable broad-market environment.',
      },
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/brokers/status')) {
          return new Response(JSON.stringify(makeBrokerStatus()), { status: 200 });
        }
        if (url.includes('/api/recommendations/nifty')) {
          return new Response(JSON.stringify(makeNiftyPayload()), { status: 200 });
        }
        if (url.includes('/api/recommendations/equities')) {
          return new Response(JSON.stringify(eqPayload), { status: 200 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<TopShortlistedTradesPage />);

    await waitFor(() => {
      expect(screen.getByLabelText('Broad-Market Context')).toBeInTheDocument();
    });
    expect(screen.getByText('WEAK_RISK_OFF_BREADTH')).toBeInTheDocument();
    expect(screen.getByText(/Market participation is weak despite positive daily advances/)).toBeInTheDocument();
    expect(screen.getByText(/does not independently confirm a trade/i)).toBeInTheDocument();
    expect(screen.getByText('Above 20-DMA: 22.81%')).toBeInTheDocument();

    const inspectButtons = screen.getAllByRole('button', { name: 'Inspect Details' });
    expect(inspectButtons.length).toBeGreaterThan(1);
    fireEvent.click(inspectButtons[1]!);
    await waitFor(() => {
      fireEvent.click(screen.getByRole('tab', { name: 'Missing Evidence' }));
      expect(screen.getByText(/Delivery participation: UNAVAILABLE/)).toBeInTheDocument();
    });
  });

  it('renders ShadowValidationSummaryCard with INSUFFICIENT_BUY_HISTORY and simulated portfolio disclosures', async () => {
    const eqPayload = {
      ...makeEquityPayload(),
      historical_validation: {
        status: 'AVAILABLE',
        total_signals: 304,
        resolved_trades: 297,
        unresolved_or_excluded: 7,
        overall_descriptive: {
          win_rate_pct: 37.37,
          avg_net_return_pct: -1.6042,
          profit_factor: 0.4895,
          max_drawdown_pct: 99.5727,
        },
        archive_provenance: {
          session_count: 38,
          latest_session: '2027-01-01',
          archive_source: 'candidate_34',
        },
        decision_cohorts: {
          buy_history_status: 'INSUFFICIENT_BUY_HISTORY',
          substitutes_watch_for_buy: false,
          cohorts: {
            BUY: { cohort: 'BUY', status: 'INSUFFICIENT_BUY_HISTORY', total_signals: 0, resolved_signals: 0, unresolved_signals: 0, avg_net_return_pct: null },
            WATCH: { cohort: 'WATCH', status: 'AVAILABLE', total_signals: 223, resolved_signals: 218, unresolved_signals: 5, avg_net_return_pct: -1.6834, unique_signal_dates: 13 },
            NO_TRADE: { cohort: 'NO_TRADE', status: 'AVAILABLE', total_signals: 81, resolved_signals: 79, unresolved_signals: 2, avg_net_return_pct: -1.3857, unique_signal_dates: 12 },
          },
        },
        portfolio_simulation: {
          status: 'AVAILABLE',
          methodology: 'DAILY_EQUAL_WEIGHT_MARK_TO_MARKET_DESCRIPTIVE_SHADOW',
          capital_assumption: 'NORMALIZED_UNIT_EQUITY_1.0_NO_CURRENCY_AMOUNT_INVENTED',
          position_slot_limit: null,
          max_simultaneous_positions: 116,
          missing_price_marks: 0,
          max_drawdown_pct: 5.7452,
          ending_equity_multiple: 0.957201,
          baseline_comparison: { sequential_trade_max_drawdown_pct: 99.5727 },
        },
        context_diagnostics: {
          by_market_regime: { DOWNTREND: {}, SIDEWAYS: {}, TRANSITION: {} },
        },
      },
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/brokers/status')) {
          return new Response(JSON.stringify(makeBrokerStatus()), { status: 200 });
        }
        if (url.includes('/api/recommendations/nifty')) {
          return new Response(JSON.stringify(makeNiftyPayload()), { status: 200 });
        }
        if (url.includes('/api/recommendations/equities')) {
          return new Response(JSON.stringify(eqPayload), { status: 200 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<TopShortlistedTradesPage />);

    await waitFor(() => {
      expect(screen.getByLabelText('Shadow Validation Summary')).toBeInTheDocument();
    });
    expect(screen.getByText('INSUFFICIENT_BUY_HISTORY')).toBeInTheDocument();
    expect(
      screen.getByText(/BUY performance cannot yet be evaluated because no resolved historical BUY trades are available/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/Historical WATCH trades had negative average returns/i)).toBeInTheDocument();
    expect(screen.getByText(/0\.9572/)).toBeInTheDocument();
    expect(screen.getByText(/5\.75%/)).toBeInTheDocument();
    expect(
      screen.getByText(/Portfolio results are simulated historical diagnostics, not actual account performance/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/DOWNTREND, SIDEWAYS, TRANSITION/)).toBeInTheDocument();
    expect(screen.getByText('Win Rate: 37.37%')).toBeInTheDocument();
    expect(screen.getByText('Avg Net: -1.6042%')).toBeInTheDocument();
    expect(screen.getByText('Profit Factor: 0.4895')).toBeInTheDocument();
    expect(screen.getByText('Max Drawdown: 99.5727%')).toBeInTheDocument();
  });

  it('renders SIDEWAYS counterfactual shadow separately with SHADOW ONLY disclaimer', async () => {
    const eqPayload = {
      ...makeEquityPayload(),
      historical_validation: {
        status: 'AVAILABLE',
        decision_cohorts: {
          buy_history_status: 'INSUFFICIENT_BUY_HISTORY',
          cohorts: {
            BUY: { cohort: 'BUY', status: 'INSUFFICIENT_BUY_HISTORY', total_signals: 0, resolved_signals: 0, avg_net_return_pct: null },
          },
        },
        sideways_counterfactual_shadow: {
          shadow_label: 'SIDEWAYS_COUNTERFACTUAL_SHADOW',
          is_actual_buy_trade: false,
          disclaimer: 'SHADOW ONLY — NOT A LIVE BUY SIGNAL',
          status: 'AVAILABLE',
          total_sideways_candidates_evaluated: 158,
          hypothetical_signals: 42,
          resolved_signals: 40,
          unresolved_signals: 2,
          win_rate_pct: 42.5,
          avg_net_return_pct: -0.95,
          median_net_return_pct: -0.8,
          profit_factor: 0.61,
        },
      },
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/brokers/status')) {
          return new Response(JSON.stringify(makeBrokerStatus()), { status: 200 });
        }
        if (url.includes('/api/recommendations/nifty')) {
          return new Response(JSON.stringify(makeNiftyPayload()), { status: 200 });
        }
        if (url.includes('/api/recommendations/equities')) {
          return new Response(JSON.stringify(eqPayload), { status: 200 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<TopShortlistedTradesPage />);

    await waitFor(() => {
      expect(screen.getByLabelText('SIDEWAYS Counterfactual Shadow')).toBeInTheDocument();
    });
    expect(screen.getByText('SIDEWAYS_COUNTERFACTUAL_SHADOW')).toBeInTheDocument();
    expect(screen.getByText('SHADOW ONLY — NOT A LIVE BUY SIGNAL')).toBeInTheDocument();
    expect(screen.getByText(/Evaluated: 158/)).toBeInTheDocument();
    expect(screen.getByText(/Win Rate: 42\.50%/)).toBeInTheDocument();
    expect(screen.queryByText(/\+42\.50%/)).not.toBeInTheDocument();
    expect(screen.getByText(/Avg Net: -0\.95%/)).toBeInTheDocument();
    expect(screen.getByText(/Median Net: -0\.80%/)).toBeInTheDocument();
    expect(screen.getByText('INSUFFICIENT_BUY_HISTORY')).toBeInTheDocument();
  });

  it('shows explicit Unavailable when portfolio simulation is missing and never turns null into zero', async () => {
    const eqPayload = {
      ...makeEquityPayload(),
      historical_validation: {
        status: 'AVAILABLE',
        decision_cohorts: {
          buy_history_status: 'INSUFFICIENT_BUY_HISTORY',
          cohorts: {
            BUY: { cohort: 'BUY', status: 'INSUFFICIENT_BUY_HISTORY', total_signals: 0, resolved_signals: 0, avg_net_return_pct: null },
            WATCH: { cohort: 'WATCH', status: 'NO_SIGNALS', total_signals: 0, resolved_signals: 0, avg_net_return_pct: null },
            NO_TRADE: { cohort: 'NO_TRADE', status: 'NO_SIGNALS', total_signals: 0, resolved_signals: 0, avg_net_return_pct: null },
          },
        },
      },
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/brokers/status')) {
          return new Response(JSON.stringify(makeBrokerStatus()), { status: 200 });
        }
        if (url.includes('/api/recommendations/nifty')) {
          return new Response(JSON.stringify(makeNiftyPayload()), { status: 200 });
        }
        if (url.includes('/api/recommendations/equities')) {
          return new Response(JSON.stringify(eqPayload), { status: 200 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<TopShortlistedTradesPage />);

    await waitFor(() => {
      expect(screen.getByLabelText('Shadow Validation Summary')).toBeInTheDocument();
    });
    expect(screen.getByText(/Portfolio shadow simulation unavailable/i)).toBeInTheDocument();
    expect(screen.queryByText(/0\.00%/)).not.toBeInTheDocument();
  });

  it('renders BUY Opportunity Readiness Funnel with market-gate blocker and reconciliation', async () => {
    const eqPayload = {
      ...makeEquityPayload(),
      buy_readiness_funnel: {
        status: 'NO_BUY_OPPORTUNITIES',
        session_date: '2027-01-01',
        data_source: 'PUBLIC_NSE_EOD',
        data_freshness: 'HISTORICAL_EOD',
        market_regime: 'DOWNTREND',
        market_gate_open: false,
        primary_reason_code: 'MARKET_REGIME_DOWNTREND',
        primary_explanation:
          'The market is not in an eligible upward trend (DOWNTREND). 12 stock(s) passed stock-level breakout, relative-strength, and volume checks, but stock-level eligibility does not override the market-wide UPTREND gate.',
        universe_count: 175,
        stock_buy_ready_count: 12,
        final_buy_count: 0,
        reconciliation_check: {
          mutually_exclusive_sum: 175,
          universe_count: 175,
          is_reconciled: true,
        },
        stages: [
          {
            stage_id: 'eligible_universe',
            label: 'Eligible Evaluated Universe',
            scope: 'UNIVERSE',
            entering_count: 175,
            passed_count: 175,
            blocked_count: 0,
            missing_or_insufficient_count: 0,
            denominator: 175,
            reason_code: 'EVALUATED_UNIVERSE',
            explanation: 'Unique NSE equities evaluated from the active research archive.',
          },
          {
            stage_id: 'market_regime_gate',
            label: 'Market Regime Gate (UPTREND Only)',
            scope: 'MARKET_WIDE',
            entering_count: 12,
            passed_count: 0,
            blocked_count: 12,
            missing_or_insufficient_count: 0,
            denominator: 12,
            reason_code: 'MARKET_REGIME_DOWNTREND',
            explanation: 'The market is not in an eligible upward trend.',
          },
        ],
        overlapping_secondary_diagnostics: {
          label: 'OVERLAPPING_DIAGNOSTICS_DO_NOT_SUM',
          missing_volume_evidence: 3,
          missing_delivery_evidence: 1,
          non_positive_rs_20d: 4,
          volume_below_1_2x: 8,
          counter_trend_confirmed_breakouts: 25,
        },
      },
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/brokers/status')) {
          return new Response(JSON.stringify(makeBrokerStatus()), { status: 200 });
        }
        if (url.includes('/api/recommendations/nifty')) {
          return new Response(JSON.stringify(makeNiftyPayload()), { status: 200 });
        }
        if (url.includes('/api/recommendations/equities')) {
          return new Response(JSON.stringify(eqPayload), { status: 200 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<TopShortlistedTradesPage />);

    await waitFor(() => {
      expect(screen.getByLabelText('BUY Opportunity Readiness Funnel')).toBeInTheDocument();
    });
    expect(screen.getByText('Market Gate: BLOCKED (DOWNTREND)')).toBeInTheDocument();
    expect(screen.getByText('Why are there no BUY opportunities?')).toBeInTheDocument();
    expect(screen.getByText(/does not override the market-wide UPTREND gate/i)).toBeInTheDocument();
    expect(screen.getByText('175 / 175')).toBeInTheDocument();
    expect(screen.getByText('0 / 12')).toBeInTheDocument();
    expect(screen.getByText(/RECONCILED/)).toBeInTheDocument();
  });

  it('renders MarketScenarioCard and Multi-Horizon Breakdown separating research-only SHORT', async () => {
    const baseEq = makeEquityPayload();
    const firstWatch = baseEq.watch_candidates?.[0];
    const eqPayload = {
      ...baseEq,
      market_scenario: {
        scenario_regime: 'DOWNTREND',
        session_date: '2027-01-01',
        data_source: 'PUBLIC_NSE_EOD',
        data_freshness: 'HISTORICAL_EOD',
        is_live: false,
        summary: 'Market is in a DOWNTREND. Bullish BUY is paused and derivatives data is unavailable.',
        supporting_evidence: ['Causal NIFTY 50 pivot regime: DOWNTREND.'],
        strategies: {
          bullish_cash: { production_enabled: true, status: 'WAIT_REGIME_BLOCKED' },
          bearish_cash: { production_enabled: false, status: 'SHORT_RESEARCH_ONLY' },
          sideways_cash: { production_enabled: false, status: 'SIDEWAYS_RESEARCH_ONLY' },
          futures: { production_enabled: false, status: 'DERIVATIVES_DATA_UNAVAILABLE' },
          options: { production_enabled: false, status: 'DERIVATIVES_DATA_UNAVAILABLE' },
        },
      },
      horizon_capabilities: {
        INTRADAY: { status: 'UNAVAILABLE' },
        SWING: { status: 'PARTIALLY_AVAILABLE' },
        POSITIONAL: { status: 'INSUFFICIENT_HISTORY' },
      },
      watch_candidates: firstWatch
        ? [
            {
              ...firstWatch,
              multi_horizon: {
                symbol: firstWatch.symbol,
                horizons: {
                  SWING_LONG: {
                    strategy_id: 'eq_swing_breakout_v1',
                    production_enabled: true,
                    direction: 'NO_TRADE',
                    expected_holding_window: { intended_horizon_sessions: 5, status: 'EXPECTED_HOLDING_PERIOD_UNAVAILABLE' },
                    validation_status: 'INSUFFICIENT_BUY_HISTORY',
                    data_freshness: 'HISTORICAL_EOD',
                  },
                  SWING_SHORT: {
                    strategy_id: 'eq_swing_breakdown_research_v0',
                    production_enabled: false,
                    direction: 'SHORT',
                    expected_holding_window: { intended_horizon_sessions: 5, status: 'EXPECTED_HOLDING_PERIOD_UNAVAILABLE' },
                    validation_status: 'INCOMPLETE_NOT_VALIDATED',
                    data_freshness: 'HISTORICAL_EOD',
                  },
                  INTRADAY: {
                    strategy_id: 'eq_intraday_long_v0',
                    production_enabled: false,
                    direction: 'NO_TRADE',
                    expected_holding_window: { intended_horizon_sessions: 1, status: 'EXPECTED_HOLDING_PERIOD_UNAVAILABLE' },
                    validation_status: 'UNAVAILABLE_INSUFFICIENT_MULTI_DAY_INTRADAY_HISTORY',
                    data_freshness: 'UNAVAILABLE',
                  },
                  POSITIONAL: {
                    strategy_id: 'eq_positional_trend_v0',
                    production_enabled: false,
                    direction: 'NO_TRADE',
                    expected_holding_window: { intended_horizon_sessions: 20, status: 'EXPECTED_HOLDING_PERIOD_UNAVAILABLE' },
                    validation_status: 'INSUFFICIENT_HISTORY',
                    data_freshness: 'INSUFFICIENT_HISTORY',
                  },
                },
              },
            },
          ]
        : [],
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/brokers/status')) {
          return new Response(JSON.stringify(makeBrokerStatus()), { status: 200 });
        }
        if (url.includes('/api/recommendations/nifty')) {
          return new Response(JSON.stringify(makeNiftyPayload()), { status: 200 });
        }
        if (url.includes('/api/recommendations/equities')) {
          return new Response(JSON.stringify(eqPayload), { status: 200 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<TopShortlistedTradesPage />);

    await waitFor(() => {
      expect(screen.getByLabelText('Market Scenario Intelligence')).toBeInTheDocument();
    });
    expect(screen.getByText('SHORT_RESEARCH_ONLY')).toBeInTheDocument();
    expect(screen.getAllByText('DERIVATIVES_DATA_UNAVAILABLE').length).toBe(2);
    expect(screen.getByText('INTRADAY: UNAVAILABLE')).toBeInTheDocument();

    const inspectButtons = screen.getAllByRole('button', { name: 'Inspect Details' });
    expect(inspectButtons.length).toBeGreaterThan(1);
    fireEvent.click(inspectButtons[1]!);
    await waitFor(() => {
      expect(screen.getByLabelText('Multi-Horizon Breakdown')).toBeInTheDocument();
    });
    expect(screen.getByText(`Viewing details: ${firstWatch?.symbol ?? ''}`)).toBeInTheDocument();
    expect(screen.getByLabelText(`Trade setup for ${firstWatch?.symbol ?? ''}`)).toBeInTheDocument();
    expect(screen.getByText('SHORT RESEARCH')).toBeInTheDocument();
    expect(screen.getByText('BLOCKED')).toBeInTheDocument();
    expect(screen.getByText('SWING SHORT (Research Only)')).toBeInTheDocument();
    // Phase 2M tabbed view: switch to Why This Trade? and Missing Evidence tabs
    fireEvent.click(screen.getByRole('tab', { name: 'Why This Trade?' }));
    expect(screen.getByText('In Simple Words:')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: 'Missing Evidence' }));
    expect(screen.getByText('Data Freshness')).toBeInTheDocument();
    expect(screen.getByText(/Intraday trading is not available in this session/i)).toBeInTheDocument();
    // Return to Trade Setup tab
    fireEvent.click(screen.getByRole('tab', { name: 'Trade Setup' }));
    expect(screen.getByText('Stop Loss')).toBeInTheDocument();
    expect(screen.getByText('Target')).toBeInTheDocument();
    expect(screen.getByText('Risk / Reward')).toBeInTheDocument();
    const validationLines = screen.getAllByText(/Validation:/);
    expect(validationLines.length).toBeGreaterThan(0);
    for (const line of validationLines) {
      expect(line).toHaveClass('break-words', '[overflow-wrap:anywhere]');
    }
    fireEvent.click(screen.getByRole('button', { name: `Hide details for ${firstWatch?.symbol ?? ''}` }));
    await waitFor(() => {
      expect(screen.queryByLabelText('Multi-Horizon Breakdown')).not.toBeInTheDocument();
    });
  });

  it('searches full evaluated universe for stock outside initial slice and opens detail panel', async () => {
    const baseEq = makeEquityPayload();
    const aoneItem = {
      symbol: 'AONESTEELS',
      exchange: 'NSE',
      decision: 'NO_TRADE',
      decision_reason_code: 'SHORT_RESEARCH_ONLY',
      data_freshness: 'HISTORICAL_EOD',
      data_source: 'PUBLIC_NSE_EOD',
      observation_date: '2027-01-01',
      last_eod_close: 322.45,
      market_regime: 'DOWNTREND',
      breakout_status: 'REJECTED',
      explanation: 'AONESTEELS is outside the initial 20 NO_TRADE slice.',
      indicator_evidence: {
        rs_vs_nifty_20d_pct: -37.88,
        volume_ratio_vs_20d: 2.33,
        delivery_pct: 52.57,
      },
      opportunity_ranking: {
        ranking_score: 28.0,
        rank: 150,
        priority_group: 'Monitor Only',
        lifecycle_state: 'INVALIDATED',
      },
    };

    const fetchMock = vi.fn(async (url: string) => {
      if (url.includes('/api/brokers/status')) {
        return new Response(JSON.stringify(makeBrokerStatus()), { status: 200 });
      }
      if (url.includes('/api/recommendations/nifty')) {
        return new Response(JSON.stringify(makeNiftyPayload()), { status: 200 });
      }
      if (url.includes('/api/recommendations/equities')) {
        if (url.includes('search=AONESTEELS')) {
          return new Response(
            JSON.stringify({
              ...baseEq,
              search_query: 'AONESTEELS',
              search_status: 'FOUND',
              search_match_count: 1,
              search_results: [aoneItem],
            }),
            { status: 200 },
          );
        }
        if (url.includes('search=MISSING99')) {
          return new Response(
            JSON.stringify({
              ...baseEq,
              search_query: 'MISSING99',
              search_status: 'NOT_IN_EVALUATED_UNIVERSE',
              search_match_count: 0,
              search_results: [],
            }),
            { status: 200 },
          );
        }
        if (url.includes('search=LOWHIST')) {
          return new Response(
            JSON.stringify({
              ...baseEq,
              search_query: 'LOWHIST',
              search_status: 'DATA_UNAVAILABLE',
              search_match_count: 1,
              search_results: [
                {
                  ...aoneItem,
                  symbol: 'LOWHIST',
                  decision: 'INSUFFICIENT_HISTORY',
                  explanation: 'Not enough EOD sessions.',
                },
              ],
            }),
            { status: 200 },
          );
        }
        if (url.includes('search=ERRSYM')) {
          return new Response(JSON.stringify({ error: 'Search backend error' }), { status: 500 });
        }
        if (url.includes('search=OLDBACKEND')) {
          // Simulates a pre-2L backend that ignores ?search= and omits search_status
          return new Response(JSON.stringify(baseEq), { status: 200 });
        }
        return new Response(JSON.stringify(baseEq), { status: 200 });
      }
      throw new Error(`Unexpected call: ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<TopShortlistedTradesPage />);

    await waitFor(() => {
      expect(screen.getByLabelText('Filter equity recommendations')).toBeInTheDocument();
    });

    const input = screen.getByLabelText('Filter equity recommendations');

    // 1. Found stock outside initial slice -> inspect details works
    fireEvent.change(input, { target: { value: '  AONESTEELS  ' } });
    await waitFor(() => {
      expect(screen.getByText(/FOUND:/)).toBeInTheDocument();
      expect(screen.getByText('AONESTEELS')).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Inspect Details' }));
    await waitFor(() => {
      expect(screen.getByText('Viewing details: AONESTEELS')).toBeInTheDocument();
      expect(screen.getByLabelText('Trade setup for AONESTEELS')).toBeInTheDocument();
    });

    // 2. Unknown symbol -> explicit NOT_IN_EVALUATED_UNIVERSE
    fireEvent.change(input, { target: { value: 'MISSING99' } });
    await waitFor(() => {
      expect(screen.getByText(/NOT_IN_EVALUATED_UNIVERSE:/)).toBeInTheDocument();
    });

    // 3. Insufficient history -> explicit DATA_UNAVAILABLE
    fireEvent.change(input, { target: { value: 'LOWHIST' } });
    await waitFor(() => {
      expect(screen.getByText(/DATA_UNAVAILABLE:/)).toBeInTheDocument();
    });

    // 4. API failure -> explicit SEARCH_ERROR
    fireEvent.change(input, { target: { value: 'ERRSYM' } });
    await waitFor(() => {
      expect(screen.getByText(/SEARCH_ERROR:/)).toBeInTheDocument();
    });

    // 4b. Pre-2L backend omitting search_status -> fail closed as SEARCH_ERROR (never NOT_IN_EVALUATED_UNIVERSE)
    fireEvent.change(input, { target: { value: 'OLDBACKEND' } });
    await waitFor(() => {
      expect(screen.getByText(/SEARCH_ERROR:/)).toBeInTheDocument();
      expect(screen.getAllByText(/Restart the TradeLens runtime/i).length).toBeGreaterThan(0);
    });
    expect(screen.queryByText(/NOT_IN_EVALUATED_UNIVERSE:/)).not.toBeInTheDocument();

    // 5. Clear search -> normal shortlist restored
    fireEvent.change(input, { target: { value: '' } });
    await waitFor(() => {
      expect(screen.queryByText(/SEARCH_ERROR:/)).not.toBeInTheDocument();
    });
  });
});
