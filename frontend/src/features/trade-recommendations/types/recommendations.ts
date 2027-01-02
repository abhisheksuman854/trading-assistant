import type { DataFreshness } from '../../../types';
import type { OpportunityRankingPayload, SetupProgressionInfo } from '../../opportunity-scanner/types/opportunity';

export type RecommendationDecision =
  | 'BUY'
  | 'SELL'
  | 'WATCH'
  | 'NO_TRADE'
  | 'VETOED'
  | 'INSUFFICIENT_DATA'
  | 'INSUFFICIENT_HISTORY'
  | 'UNAVAILABLE';

export interface NiftyMultiTimeframeInfo {
  readonly higher_tf_bias?: string;
  readonly lower_tf_bias?: string;
  readonly agreement?: string;
  readonly explanation?: string;
}

export interface NiftyVolumeParticipationInfo {
  readonly status?: string;
  readonly latest_volume?: number | null;
  readonly avg_volume_20?: number | null;
  readonly ratio?: number | null;
  readonly detail?: string;
}

export interface NiftyStructuralLevels {
  readonly support?: number | null;
  readonly resistance?: number | null;
  readonly pivot?: number | null;
  readonly method?: string;
}

export interface NiftyRecommendationDetail {
  readonly instrument?: string;
  readonly exchange?: string;
  readonly horizon: 'INTRADAY' | 'SWING' | string;
  readonly decision: RecommendationDecision | string;
  readonly signal_direction?: string;
  readonly market_regime?: string;
  readonly technical_reasons?: readonly string[];
  readonly multi_timeframe?: NiftyMultiTimeframeInfo;
  readonly volume_participation?: NiftyVolumeParticipationInfo;
  readonly structural_levels?: NiftyStructuralLevels;
  readonly entry_condition?: string | null;
  readonly invalidation_condition?: string | null;
  readonly stop_loss_reference?: number | null;
  readonly target_reference?: number | null;
  readonly risk_reward_ratio?: number | null;
  readonly data_freshness?: DataFreshness | string;
  readonly source_provenance?: string;
  readonly closed_candles_used?: number | null;
  readonly provisional_candle_present?: boolean;
  readonly latest_timestamp?: string | null;
  readonly missing_evidence?: readonly string[];
  readonly known_limitations?: readonly string[];
  readonly qualification_explanation?: string;
  readonly ranking?: {
    readonly composite_rank_score?: number | null;
    readonly calibrated_probability?: number | null;
    readonly probability_status?: string;
  };
  readonly order_execution_enabled?: boolean;
}

export interface NiftyRecommendationsPayload {
  readonly generated_at?: string;
  readonly instrument?: string;
  readonly exchange?: string;
  readonly horizon_filter?: string;
  readonly market_regime?: string;
  readonly intraday_suitable?: boolean;
  readonly swing_suitable?: boolean;
  readonly actionable_count?: number;
  readonly watch_count?: number;
  readonly rejected_count?: number;
  readonly recommendations: readonly NiftyRecommendationDetail[];
  readonly order_execution_enabled: boolean;
}

export interface EquityPriceProvenance {
  readonly price?: number | null;
  readonly source?: string;
  readonly exchange_session_date?: string | null;
  readonly observation_timestamp?: string | null;
  readonly data_freshness?: DataFreshness | string;
  readonly is_live_current?: boolean;
  readonly is_historical_eod?: boolean;
  readonly staleness_warning?: string | null;
}

export interface EquityDecisionTimingSwing {
  readonly decision_state?: string;
  readonly horizon?: string;
  readonly data_provenance?: string;
  readonly data_freshness?: DataFreshness | string;
  readonly observed_at?: string | null;
  readonly supporting_evidence?: readonly string[];
  readonly blocking_conditions?: readonly string[];
  readonly weakening_warnings?: readonly string[];
  readonly missing_evidence?: readonly string[];
  readonly market_regime_context?: string;
  readonly next_upgrade_requirements?: readonly string[];
  readonly invalidation_conditions?: readonly string[];
  readonly explanation?: string;
}

export interface EquityRecommendationDetail {
  readonly symbol: string;
  readonly company_name?: string | null;
  readonly isin?: string | null;
  readonly exchange?: string;
  readonly observation_date?: string | null;
  readonly data_freshness?: DataFreshness | string;
  readonly data_source?: string;
  readonly price_provenance?: EquityPriceProvenance;
  readonly decision: RecommendationDecision | string;
  readonly strategy_version?: string | null;
  readonly breakout_status?: string;
  readonly market_regime?: string;
  readonly entry_condition?: string | null;
  readonly invalidation_condition?: string | null;
  readonly last_eod_close?: number | null;
  readonly daily_change_pct?: number | null;
  readonly turnover_cr?: number | null;
  readonly qualification_reasons?: readonly string[];
  readonly rejection_reasons?: readonly string[];
  readonly risk_flags?: readonly string[];
  readonly missing_evidence?: readonly string[];
  readonly explanation?: string;
  readonly decision_timing?: {
    readonly primary_decision_state?: string;
    readonly primary_explanation?: string;
    readonly swing?: EquityDecisionTimingSwing;
  };
  readonly setup_progression?: SetupProgressionInfo;
  readonly opportunity_ranking?: OpportunityRankingPayload;
  readonly ranking?: {
    readonly composite_rank_score?: number | null;
    readonly calibrated_probability?: number | null;
  };
}

export interface MarketContextInfo {
  readonly market_regime?: string;
  readonly breadth_regime?: string;
  readonly pct_above_20_sma?: number | null;
  readonly advance_decline_ratio?: number | null;
  readonly provenance?: string;
  readonly session_date?: string | null;
  readonly data_status?: string;
  readonly summary?: string;
}

export interface EquityRecommendationsPayload {
  readonly generated_at?: string;
  readonly status?: string;
  readonly archive_source?: string;
  readonly data_source?: string;
  readonly data_freshness?: DataFreshness | string;
  readonly session_date?: string | null;
  readonly market_regime?: string;
  readonly market_context?: MarketContextInfo;
  readonly decision_counts?: Record<string, number>;
  readonly buy_candidates?: readonly EquityRecommendationDetail[];
  readonly watch_candidates?: readonly EquityRecommendationDetail[];
  readonly rejected_samples?: readonly EquityRecommendationDetail[];
  readonly no_actionable_reason?: string | null;
  readonly universe_summary?: {
    readonly coverage?: {
      readonly earliest_session?: string | null;
      readonly latest_session?: string | null;
      readonly session_count?: number | null;
    } | null;
  } | null;
  readonly historical_validation?: {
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
  } | null;
  readonly order_execution_enabled: boolean;
}

export interface ScanVetoItem {
  readonly symbol: string;
  readonly name?: string | null;
  readonly veto_reasons?: readonly string[];
  readonly decision?: string;
}
