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

export interface MarketIndexQuote {
  readonly name?: string;
  readonly index_name?: string;
  readonly symbol?: string;
  readonly value?: number | null;
  readonly previous_close?: number | null;
  readonly close?: number | null;
  readonly open?: number | null;
  readonly high?: number | null;
  readonly low?: number | null;
  readonly ltp?: number | null;
  readonly volume?: number | null;
  readonly turnover_cr?: number | null;
  readonly session_date?: string | null;
  readonly previous_session_date?: string | null;
  readonly change_pts?: number | null;
  readonly change_pct?: number | null;
  readonly provenance?: string;
  readonly data_status?: string;
  readonly data_source?: string;
  readonly source?: string;
  readonly price_classification?: string;
  readonly market_session_status?: string;
  readonly freshness_status?: string;
  readonly is_live?: boolean;
  readonly source_timestamp?: string | null;
  readonly receipt_timestamp?: string | null;
  readonly exchange_timestamp_utc?: string | null;
  readonly received_at_utc?: string | null;
  readonly last_updated_at?: string | null;
  readonly timestamp?: string | null;
}

export interface MarketOverviewData {
  readonly index_snapshot?: Record<string, MarketIndexQuote>;
  readonly advances?: number | null;
  readonly declines?: number | null;
  readonly unchanged?: number | null;
  readonly advance_decline_ratio?: number | null;
  readonly pct_advancing?: number | null;
  readonly pct_above_5_sma?: number | null;
  readonly pct_above_20_sma?: number | null;
  readonly pct_above_50_sma?: number | null;
  readonly new_20d_closing_highs?: number | null;
  readonly new_20d_closing_lows?: number | null;
  readonly window_lookback_sessions?: number | null;
  readonly new_window_closing_highs?: number | null;
  readonly new_window_closing_lows?: number | null;
  readonly eligible_count?: number | null;
  readonly excluded_count?: number | null;
  readonly zero_or_missing_volume_count?: number | null;
  readonly available_history_sessions?: number | null;
}

export interface MarketMoverItem {
  readonly symbol: string;
  readonly isin: string;
  readonly close: number;
  readonly prev_close: number;
  readonly change_pts: number;
  readonly change_pct: number;
  readonly turnover: number;
  readonly volume?: number | null;
  readonly session_date: string;
  readonly previous_session_date?: string | null;
  readonly source: string;
  readonly data_status: string;
}

export interface MarketMoversPayload {
  readonly top_gainers: readonly MarketMoverItem[];
  readonly top_losers: readonly MarketMoverItem[];
  readonly heatmap_tiles: readonly MarketMoverItem[];
  readonly liquidity_threshold: number;
  readonly session_date?: string | null;
  readonly previous_session_date?: string | null;
  readonly data_status: string;
  readonly source: string;
  readonly is_live?: boolean;
}

export interface MarketIntelligenceResponse {
  readonly status: 'AVAILABLE' | 'UNAVAILABLE' | string;
  readonly archive_source?: string;
  readonly session_date?: string | null;
  readonly available_dates?: readonly string[];
  readonly date_range?: { readonly start: string; readonly end: string } | null;
  readonly freshness_notice?: string;
  readonly reason?: string;
  readonly market_overview?: MarketOverviewData;
  readonly market_movers?: MarketMoversPayload;
  readonly sector_indices?: readonly MarketIndexQuote[];
  readonly opportunity_shortlist?: readonly Record<string, unknown>[];
  readonly avoid_watch?: readonly Record<string, unknown>[];
  readonly etf_research_results?: readonly Record<string, unknown>[];
  readonly methodology_and_provenance?: Record<string, unknown>;
  readonly liquidity_policy?: Record<string, unknown>;
}
