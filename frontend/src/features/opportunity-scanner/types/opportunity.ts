import type { DataFreshness } from '../../../types';
import type { LifecycleState } from '../../../types/opportunity';

export type SetupProgressionState =
  | 'IMPROVING'
  | 'UNCHANGED'
  | 'DETERIORATING'
  | 'INVALIDATED'
  | 'INSUFFICIENT_EVIDENCE';

export type OpportunityDecision =
  | 'BUY'
  | 'WATCH'
  | 'NO_TRADE'
  | 'INSUFFICIENT_DATA'
  | 'INSUFFICIENT_HISTORY'
  | 'UNAVAILABLE';

export interface SetupProgressionInfo {
  readonly progression_state?: SetupProgressionState | string;
  readonly state?: SetupProgressionState | string;
  readonly direction?: SetupProgressionState | string;
  readonly decision_state?: string;
  readonly explanation?: string;
  readonly summary?: string;
  readonly evidence?: readonly string[];
}

export interface DeliveryQualityInfo {
  readonly delivery_pct?: number | null;
  readonly status?: 'AVAILABLE' | 'UNAVAILABLE' | 'INSUFFICIENT_HISTORY' | string;
}

export interface OpportunityRankingPayload {
  readonly ranking_score?: number | null;
  readonly rank?: number | null;
  readonly priority_group?: string | null;
  readonly lifecycle_state?: string | null;
  readonly delivery_quality?: DeliveryQualityInfo;
  readonly factor_breakdown?: Record<string, number | string | null>;
  readonly ranking_explanation?: string | null;
}

export interface DecisionTimingHorizon {
  readonly decision?: OpportunityDecision | string;
  readonly timing_state?: string;
  readonly provenance?: string;
  readonly freshness?: DataFreshness | string;
  readonly summary?: string;
  readonly reason?: string;
}

export interface DecisionTimingInfo {
  readonly swing?: DecisionTimingHorizon;
  readonly intraday?: DecisionTimingHorizon;
}

export interface StructuralLevelsInfo {
  readonly last_eod_close?: number | null;
  readonly reference_20d_sma?: number | null;
  readonly reference_20d_closing_high?: number | null;
  readonly level_semantics?: string;
}

export interface OpportunityAssessmentRow {
  readonly symbol: string;
  readonly company_name?: string | null;
  readonly isin?: string | null;
  readonly exchange?: string;
  readonly lifecycle_state: LifecycleState | string;
  readonly decision?: OpportunityDecision | string;
  readonly opportunity_ranking?: OpportunityRankingPayload;
  readonly priority_score?: number | null;
  readonly priority_group?: string | null;
  readonly rank?: number | null;
  readonly score_components?: Record<string, number | null>;
  readonly setup_progression?: SetupProgressionInfo | SetupProgressionState | string;
  readonly decision_timing?: DecisionTimingInfo;
  readonly structural_levels?: StructuralLevelsInfo;
  readonly data_source?: string;
  readonly data_freshness?: DataFreshness | string;
  readonly session_date?: string | null;
  readonly assessed_at?: string | null;
  readonly market_regime?: string | null;
  readonly breakout_status?: string | null;
  readonly risk_classification?: string | null;
  readonly failure_warning?: string | null;
  readonly supporting_evidence?: readonly string[];
  readonly warning_conditions?: readonly string[];
  readonly missing_evidence?: readonly string[];
  readonly strengthening_conditions?: readonly string[];
  readonly invalidation_conditions?: readonly string[];
  readonly reason_codes?: readonly string[];
  readonly explanation?: string | null;
}

export interface HistoricalValidationMetrics {
  readonly status?: string;
  readonly detail?: string;
  readonly resolved_trades?: number;
  readonly win_rate_pct?: number;
  readonly avg_net_return_pct?: number;
  readonly profit_factor?: number | null;
  readonly max_drawdown_pct?: number;
  readonly archive_provenance?: {
    readonly session_count?: number | null;
    readonly earliest_session?: string | null;
    readonly latest_session?: string | null;
    readonly benchmark?: string | null;
    readonly archive_source?: string | null;
  } | null;
  readonly out_of_sample_second_half?: {
    readonly resolved_trades?: number;
    readonly win_rate_pct?: number;
    readonly avg_net_return_pct?: number;
    readonly profit_factor?: number | null;
    readonly max_drawdown_pct?: number;
  };
  readonly warnings?: readonly string[];
}

export interface ScannerPaginationInfo {
  readonly limit: number;
  readonly offset: number;
  readonly matched_count: number;
  readonly returned_count: number;
  readonly has_prev: boolean;
  readonly has_next: boolean;
  readonly page: number;
  readonly total_pages: number;
}
