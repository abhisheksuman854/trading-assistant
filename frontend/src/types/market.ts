import type { DataFreshness } from './common';

export interface HealthResponse {
  readonly engine_status: string;
  readonly data_status: DataFreshness | string;
  readonly remote_available: boolean;
  readonly order_execution_enabled: boolean;
  readonly evaluated_at_utc: string;
  readonly signals: Record<string, unknown>;
  readonly services: Record<string, unknown>;
  readonly failure_reasons: readonly string[];
  readonly warnings: readonly string[];
  readonly status: string;
  readonly service: string;
  readonly data_source: string;
  readonly proves_live_market_data: boolean;
  readonly server_time: string;
  readonly version: string;
}

export interface ScanResponse {
  readonly data_status: DataFreshness | string;
  readonly data_source: string;
  readonly engine_status: string;
  readonly indices: readonly Record<string, unknown>[];
  readonly signals: Record<string, unknown>;
  readonly top_movers: readonly Record<string, unknown>[];
  readonly top_swing_setups: readonly Record<string, unknown>[];
  readonly top_options_setups: readonly Record<string, unknown>[];
  readonly avoid_or_vetoed: readonly Record<string, unknown>[];
  readonly all_watchlist_stocks: readonly Record<string, unknown>[];
  readonly live_readiness?: Record<string, unknown>;
  readonly failure_reasons: readonly string[];
  readonly warnings: readonly string[];
  readonly server_time: string;
}

export interface MarketIntelligenceResponse {
  readonly status: 'AVAILABLE' | 'UNAVAILABLE' | string;
  readonly archive_source?: string;
  readonly session_date?: string | null;
  readonly available_dates?: readonly string[];
  readonly date_range?: { readonly start: string; readonly end: string } | null;
  readonly freshness_notice?: string;
  readonly reason?: string;
  readonly market_overview?: Record<string, unknown>;
  readonly opportunity_shortlist?: readonly Record<string, unknown>[];
  readonly avoid_watch?: readonly Record<string, unknown>[];
  readonly etf_research_results?: readonly Record<string, unknown>[];
  readonly methodology_and_provenance?: Record<string, unknown>;
  readonly liquidity_policy?: Record<string, unknown>;
}
