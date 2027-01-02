export interface NiftyRecommendationItem {
  readonly horizon: 'INTRADAY' | 'SWING' | string;
  readonly decision: string;
  readonly provenance: string;
  readonly summary?: string;
  readonly confirmation?: string;
  readonly invalidation?: string;
  readonly stop_loss_reference: number | null;
  readonly target_reference: number | null;
  readonly calibrated_probability: number | null;
  readonly [key: string]: unknown;
}

export interface NiftyRecommendationsResponse {
  readonly horizon?: string;
  readonly recommendations: readonly NiftyRecommendationItem[];
  readonly order_execution_enabled: boolean;
}

export interface EquityRecommendationItem {
  readonly symbol: string;
  readonly decision: string;
  readonly provenance?: string;
  readonly score?: number;
  readonly setup_progression?: string;
  readonly observation_date?: string;
  readonly data_source?: string;
  readonly data_freshness?: string;
  readonly last_eod_close?: number | null;
  readonly daily_change_pct?: number | null;
  readonly explanation?: string | null;
  readonly entry_condition?: string | null;
  readonly invalidation_condition?: string | null;
  readonly missing_evidence?: readonly string[];
  readonly qualification_reasons?: readonly string[];
  readonly opportunity_ranking?: { readonly rank?: number; readonly [key: string]: unknown } | null;
  readonly price_provenance?: {
    readonly price?: number | null;
    readonly source?: string;
    readonly exchange_session_date?: string;
    readonly data_freshness?: string;
    readonly is_historical_eod?: boolean;
    readonly [key: string]: unknown;
  } | null;
  readonly [key: string]: unknown;
}

export interface EquityRecommendationsResponse {
  readonly status?: 'AVAILABLE' | 'UNAVAILABLE' | string;
  readonly archive_source?: string;
  readonly data_source?: string;
  readonly data_freshness?: string;
  readonly session_date?: string | null;
  readonly market_regime?: string | null;
  readonly market_scenario?: {
    readonly scenario_regime?: string;
    readonly session_date?: string | null;
    readonly data_source?: string;
    readonly data_freshness?: string;
    readonly is_live?: boolean;
    readonly summary?: string;
  } | null;
  readonly horizon_capabilities?: {
    readonly INTRADAY?: { readonly status?: string; readonly reason?: string };
    readonly SWING?: { readonly status?: string; readonly reason?: string };
    readonly POSITIONAL?: { readonly status?: string; readonly reason?: string };
  } | null;
  readonly no_actionable_reason?: string | null;
  readonly counts?: Record<string, number>;
  readonly decision_counts?: Record<string, number>;
  readonly buy_candidates?: readonly EquityRecommendationItem[];
  readonly watch_candidates?: readonly EquityRecommendationItem[];
  readonly recommendations?: readonly EquityRecommendationItem[];
  readonly walkforward?: Record<string, unknown> | null;
  readonly order_execution_enabled: boolean;
}
