import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useBrokerStore } from '../brokers/stores/useBrokerStore';
import { useWorkspaceStore } from '../../stores/useWorkspaceStore';
import { OpportunityScannerPage } from './components/OpportunityScannerPage';
import { resolveDatasetProvenance } from './hooks/useOpportunities';
import type { OpportunityAssessmentRow } from './types/opportunity';

function makeAssessment(overrides: Partial<OpportunityAssessmentRow>): OpportunityAssessmentRow {
  return {
    symbol: 'TCS',
    exchange: 'NSE',
    lifecycle_state: 'DEVELOPING',
    decision: 'WATCH',
    priority_score: 72.5,
    priority_group: 'HIGH',
    rank: 1,
    score_components: { trend: 25, momentum: 20 },
    setup_progression: { state: 'IMPROVING', summary: 'Volume participation increased.' },
    structural_levels: { last_eod_close: 3820.5 },
    data_source: 'PUBLIC_NSE_EOD',
    data_freshness: 'HISTORICAL_EOD',
    session_date: '2026-12-28',
    market_regime: 'RANGE',
    breakout_status: 'APPROACHING_BREAKOUT',
    supporting_evidence: ['Above 20D SMA'],
    warning_conditions: [],
    missing_evidence: ['Volume confirmation > 1.5x'],
    strengthening_conditions: ['Close above 3850'],
    invalidation_conditions: ['Close below 3700'],
    explanation: 'WATCH: TCS approaching 20D breakout.',
    ...overrides,
  };
}

function makeLifecycleResponse(opts: {
  assessments?: readonly OpportunityAssessmentRow[];
  matchedCount?: number;
  offset?: number;
  limit?: number;
  status?: string;
  reason?: string;
} = {}) {
  const assessments = opts.assessments ?? [
    makeAssessment({ symbol: 'ALPHA', decision: 'BUY', lifecycle_state: 'CONFIRMED', priority_score: 91.2, rank: 1 }),
    makeAssessment({ symbol: 'BETA', decision: 'WATCH', lifecycle_state: 'DEVELOPING', priority_score: 74.0, rank: 2 }),
    makeAssessment({
      symbol: 'GAMMA',
      decision: 'NO_TRADE',
      lifecycle_state: 'WEAKENING',
      priority_score: 40.0,
      rank: 3,
      setup_progression: { state: 'DETERIORATING' },
      data_freshness: 'STALE',
      warning_conditions: ['Failed breakout volume'],
    }),
    makeAssessment({
      symbol: 'DELTA',
      decision: 'INSUFFICIENT_DATA',
      lifecycle_state: 'INSUFFICIENT_DATA',
      priority_score: null,
      rank: null,
      setup_progression: { state: 'INSUFFICIENT_EVIDENCE' },
      data_freshness: 'UNAVAILABLE',
      structural_levels: { last_eod_close: null },
      warning_conditions: [],
      invalidation_conditions: [],
    }),
    makeAssessment({
      symbol: 'EPSILON',
      decision: 'UNAVAILABLE',
      lifecycle_state: 'UNAVAILABLE',
      priority_score: null,
      rank: null,
      setup_progression: { state: 'INSUFFICIENT_EVIDENCE' },
      data_freshness: 'UNAVAILABLE',
      structural_levels: { last_eod_close: null },
    }),
  ];

  return {
    status: opts.status ?? 'AVAILABLE',
    reason: opts.reason,
    archive_source: 'candidate_34',
    data_source: 'PUBLIC_NSE_EOD',
    data_freshness: 'HISTORICAL_EOD',
    session_date: '2026-12-28',
    market_regime: 'RANGE',
    total_assessed: 180,
    matched_count: opts.matchedCount ?? assessments.length,
    returned_count: assessments.length,
    limit: opts.limit ?? 25,
    offset: opts.offset ?? 0,
    state_counts: {
      DEVELOPING: 111,
      CONFIRMED: 1,
      WEAKENING: 3,
      INVALIDATED: 61,
      INSUFFICIENT_DATA: 2,
      UNAVAILABLE: 2,
    },
    assessments,
    order_execution_enabled: false,
  };
}

function makeEquityRecsResponse(includeWalkforward = false) {
  return {
    status: 'AVAILABLE',
    archive_source: 'candidate_34',
    session_date: '2026-12-28',
    market_regime: 'RANGE',
    decision_counts: {
      BUY: 1,
      WATCH: 72,
      NO_TRADE: 105,
    },
    recommendations: [],
    no_actionable_reason: null,
    historical_validation: includeWalkforward
      ? {
          resolved_trades: 242,
          win_rate_pct: 42.15,
          avg_net_return_pct: -0.9057,
          profit_factor: 0.6661,
          max_drawdown_pct: 95.0159,
        }
      : {
          status: 'AVAILABLE_ON_REQUEST',
        },
    order_execution_enabled: false,
  };
}

describe('Chunk 5 Feature 4: Opportunity Scanner React Migration', () => {
  beforeEach(() => {
    useBrokerStore.getState().reset();
    useWorkspaceStore.setState({
      activeWorkspace: 'opportunities',
      activeTab: 'scanner',
      workspaceMode: 'AUTO',
      sidebarOpen: false,
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('loads scanner results, displays BUY/WATCH/NO_TRADE, distinct INSUFFICIENT_DATA/UNAVAILABLE, and historical provenance', async () => {
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async (url) => {
      if (url.includes('/api/opportunities/lifecycle')) {
        return new Response(JSON.stringify(makeLifecycleResponse()), { status: 200 });
      }
      if (url.includes('/api/recommendations/equities')) {
        return new Response(JSON.stringify(makeEquityRecsResponse()), { status: 200 });
      }
      throw new Error(`Unexpected call: ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<OpportunityScannerPage />);

    await waitFor(() => {
      expect(screen.getAllByText('ALPHA').length).toBeGreaterThanOrEqual(1);
    });
    expect(screen.getAllByText('BETA').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('GAMMA').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('DELTA').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('EPSILON').length).toBeGreaterThanOrEqual(1);

    // Distinct decision badges
    expect(screen.getAllByText('BUY').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('WATCH').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('NO_TRADE').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('INSUFFICIENT_DATA').length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText('UNAVAILABLE').length).toBeGreaterThanOrEqual(2);

    // Historical provenance & stale not labelled LIVE
    expect(screen.getAllByText('Historical EOD').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('Stale').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('HISTORICAL EOD DATASET')).toBeInTheDocument();

    // Workspace mode unchanged and no broker auth or subscriptions triggered
    expect(useWorkspaceStore.getState().workspaceMode).toBe('AUTO');
    const urls = fetchMock.mock.calls.map(([u]) => u);
    expect(urls.some((u) => u.includes('/authenticate'))).toBe(false);
    expect(urls.some((u) => u.includes('/subscriptions'))).toBe(false);
  });

  it('opens OpportunityDetailPanel with non-probability score disclaimer and non-fabricated risk', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/opportunities/lifecycle')) {
          return new Response(JSON.stringify(makeLifecycleResponse()), { status: 200 });
        }
        if (url.includes('/api/recommendations/equities')) {
          return new Response(JSON.stringify(makeEquityRecsResponse()), { status: 200 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<OpportunityScannerPage />);

    await waitFor(() => {
      expect(screen.getAllByText('DELTA').length).toBeGreaterThanOrEqual(1);
    });

    // Inspect DELTA (missing risk warnings -> must state unavailable, never fabricate)
    const inspectBtns = screen.getAllByRole('button', { name: 'Inspect' });
    // Inspect ALPHA first (index 0)
    fireEvent.click(inspectBtns[0]!);
    expect(
      screen.getByText('Ranking indicator only — not a win probability, expected return, or trade order.'),
    ).toBeInTheDocument();

    // Now inspect DELTA (index 3 in desktop table; let's filter by DELTA to be unambiguous)
    fireEvent.change(screen.getByLabelText('Search symbol'), { target: { value: 'DELTA' } });
    fireEvent.click(screen.getAllByRole('button', { name: 'Inspect' })[0]!);
    expect(
      screen.getByText('Risk analysis is unavailable or no specific failure warnings were returned by the backend.'),
    ).toBeInTheDocument();
  });

  it('supports search, decision/lifecycle filters, sorting, and backend pagination', async () => {
    const requestedUrls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        requestedUrls.push(url);
        if (url.includes('/api/opportunities/lifecycle')) {
          const isPage2 = url.includes('offset=25');
          return new Response(
            JSON.stringify(
              makeLifecycleResponse({
                matchedCount: 61,
                offset: isPage2 ? 25 : 0,
                assessments: isPage2
                  ? [makeAssessment({ symbol: 'PAGE2SYM', priority_score: 55 })]
                  : [
                      makeAssessment({ symbol: 'ZETA', decision: 'WATCH', priority_score: 60 }),
                      makeAssessment({ symbol: 'ALPHA', decision: 'BUY', priority_score: 90 }),
                    ],
              }),
            ),
            { status: 200 },
          );
        }
        if (url.includes('/api/recommendations/equities')) {
          return new Response(JSON.stringify(makeEquityRecsResponse()), { status: 200 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<OpportunityScannerPage />);

    await waitFor(() => {
      expect(screen.getAllByText('ZETA').length).toBeGreaterThanOrEqual(1);
    });

    // Decision filter
    fireEvent.change(screen.getByLabelText('Filter by decision'), { target: { value: 'BUY' } });
    expect(screen.getAllByText('ALPHA').length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText('ZETA')).not.toBeInTheDocument();

    // Reset filters
    fireEvent.click(screen.getAllByRole('button', { name: 'Reset Filters' })[0]!);
    expect(screen.getAllByText('ZETA').length).toBeGreaterThanOrEqual(1);

    // Lifecycle filter triggers backend request with state=WEAKENING
    fireEvent.change(screen.getByLabelText('Filter by lifecycle state'), {
      target: { value: 'WEAKENING' },
    });
    await waitFor(() => {
      expect(requestedUrls.some((u) => u.includes('state=WEAKENING'))).toBe(true);
    });

    // Pagination Next triggers offset=25
    fireEvent.click(screen.getByRole('button', { name: 'Next' }));
    await waitFor(() => {
      expect(screen.getAllByText('PAGE2SYM').length).toBeGreaterThanOrEqual(1);
    });
    expect(requestedUrls.some((u) => u.includes('offset=25'))).toBe(true);
  });

  it('renders empty state, API error state, and protects against stale out-of-order responses', async () => {
    let resolveSlow!: (res: Response) => void;
    let callNum = 0;

    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/recommendations/equities')) {
          return new Response(JSON.stringify(makeEquityRecsResponse()), { status: 200 });
        }
        if (url.includes('/api/opportunities/lifecycle')) {
          callNum += 1;
          if (callNum === 1) {
            return new Response(JSON.stringify(makeLifecycleResponse()), { status: 200 });
          }
          if (callNum === 2) {
            return await new Promise<Response>((resolve) => {
              resolveSlow = resolve;
            });
          }
          if (callNum === 3) {
            return new Response(
              JSON.stringify(makeLifecycleResponse({ assessments: [], matchedCount: 0 })),
              { status: 200 },
            );
          }
          return new Response(JSON.stringify({ error: 'Scanner timeout' }), { status: 504 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<OpportunityScannerPage />);

    await waitFor(() => {
      expect(screen.getAllByText('ALPHA').length).toBeGreaterThanOrEqual(1);
    });

    // Trigger call 2 (WEAKENING - slow)
    fireEvent.change(screen.getByLabelText('Filter by lifecycle state'), {
      target: { value: 'WEAKENING' },
    });
    await waitFor(() => {
      expect(typeof resolveSlow).toBe('function');
    });

    // Trigger call 3 (CONFIRMED - empty) while call 2 is in flight
    fireEvent.change(screen.getByLabelText('Filter by lifecycle state'), {
      target: { value: 'CONFIRMED' },
    });

    await waitFor(() => {
      expect(screen.getByText('No opportunities match current filters')).toBeInTheDocument();
    });

    // Resolve older call 2 — must be ignored
    resolveSlow(
      new Response(
        JSON.stringify(makeLifecycleResponse({ assessments: [makeAssessment({ symbol: 'STALESYM' })] })),
        { status: 200 },
      ),
    );

    await waitFor(() => {
      expect(screen.getByText('No opportunities match current filters')).toBeInTheDocument();
    });
    expect(screen.queryByText('STALESYM')).not.toBeInTheDocument();

    // Trigger call 4 (error)
    fireEvent.click(screen.getByRole('button', { name: 'Refresh Scanner' }));
    await waitFor(() => {
      expect(screen.getByRole('alert')).toBeInTheDocument();
    });
    expect(screen.getByText('Scanner timeout')).toBeInTheDocument();
  });

  it('derives scanner provenance from dataset rather than live broker/workspace mode', () => {
    const eodData = makeLifecycleResponse();
    // Even when liveReady=true, PUBLIC_NSE_EOD remains HISTORICAL EOD DATASET
    const eodInLiveWorkspace = resolveDatasetProvenance(eodData, true);
    expect(eodInLiveWorkspace.isLiveDataset).toBe(false);
    expect(eodInLiveWorkspace.badgeLabel).toBe('HISTORICAL EOD DATASET');

    // Genuinely live dataset with liveReady=true
    const liveData = {
      ...eodData,
      data_source: 'ANGEL_ONE_WS',
      data_freshness: 'LIVE',
    };
    const liveProv = resolveDatasetProvenance(liveData, true);
    expect(liveProv.isLiveDataset).toBe(true);
    expect(liveProv.badgeLabel).toBe('LIVE DATASET');

    // Missing provenance
    const missingProv = resolveDatasetProvenance(
      { ...eodData, data_source: undefined, data_freshness: 'UNAVAILABLE', session_date: null },
      false,
    );
    expect(missingProv.isLiveDataset).toBe(false);
    expect(missingProv.badgeLabel).toBe('PROVENANCE UNAVAILABLE');
  });

  it('maps nested opportunity_ranking and setup_progression.progression_state accurately', async () => {
    const nestedRows: readonly OpportunityAssessmentRow[] = [
      makeAssessment({
        symbol: 'HARSHA',
        priority_score: null,
        rank: null,
        priority_group: null,
        opportunity_ranking: {
          ranking_score: 64.5,
          rank: 1,
          priority_group: 'Developing Opportunities',
          factor_breakdown: { lifecycle_and_timing: 60 },
          ranking_explanation: 'Developing setup in range.',
        },
        setup_progression: {
          progression_state: 'DETERIORATING',
          explanation: 'Volume faded vs prior session.',
        },
      }),
      makeAssessment({
        symbol: 'NORANK',
        priority_score: null,
        rank: null,
        priority_group: null,
        opportunity_ranking: undefined,
        setup_progression: undefined,
      }),
      makeAssessment({
        symbol: 'INVSYM',
        lifecycle_state: 'INVALIDATED',
        decision: 'NO_TRADE',
        opportunity_ranking: {
          ranking_score: 12.0,
          rank: 3,
          priority_group: 'Avoid / Invalidated',
        },
        setup_progression: {
          progression_state: 'INVALIDATED',
          explanation: 'Failed structural support.',
        },
      }),
    ];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.includes('/api/opportunities/lifecycle')) {
          return new Response(
            JSON.stringify(makeLifecycleResponse({ assessments: nestedRows })),
            { status: 200 },
          );
        }
        if (url.includes('/api/recommendations/equities')) {
          return new Response(JSON.stringify(makeEquityRecsResponse()), { status: 200 });
        }
        throw new Error(`Unexpected call: ${url}`);
      }),
    );

    render(<OpportunityScannerPage />);

    await waitFor(() => {
      expect(screen.getAllByText('HARSHA').length).toBeGreaterThanOrEqual(1);
    });

    expect(screen.getAllByText('Priority: 64.5').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('Developing Opportunities').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('DETERIORATING').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('INSUFFICIENT_EVIDENCE').length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText('INVALIDATED').length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText('Unavailable').length).toBeGreaterThanOrEqual(1);
  });
});
