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

export interface MultiHorizonSlot {
  readonly strategy_id?: string;
  readonly production_enabled?: boolean;
  readonly horizon?: string;
  readonly direction?: string;
  readonly production_decision?: string;
  readonly research_status?: string;
  readonly expected_holding_window?: {
    readonly intended_horizon_sessions?: number;
    readonly historical_median_holding_sessions?: number | null;
    readonly sample_size?: number;
    readonly status?: string;
    readonly note?: string;
  };
  readonly entry_condition?: string | null;
  readonly invalidation_condition?: string | null;
  readonly exit_condition?: string | null;
  readonly risk_reward_ratio?: number | null;
  readonly evidence_quality?: string;
  readonly validation_status?: string;
  readonly data_source?: string;
  readonly data_freshness?: string;
  readonly beginner_explanation?: string;
}

export interface MultiHorizonEquityView {
  readonly symbol?: string;
  readonly horizons?: {
    readonly INTRADAY?: MultiHorizonSlot;
    readonly SWING_LONG?: MultiHorizonSlot;
    readonly SWING_SHORT?: MultiHorizonSlot;
    readonly POSITIONAL?: MultiHorizonSlot;
  };
  readonly order_execution_enabled?: boolean;
}

export interface MarketScenarioStrategyStatus {
  readonly strategy_id?: string;
  readonly production_enabled?: boolean;
  readonly status?: string;
  readonly action_guidance?: string;
  readonly data_readiness?: string;
  readonly explanation?: string;
}

export interface MarketScenarioPayload {
  readonly scenario_regime?: string;
  readonly raw_regime?: string;
  readonly session_date?: string | null;
  readonly data_source?: string;
  readonly data_freshness?: string;
  readonly is_live?: boolean;
  readonly summary?: string;
  readonly supporting_evidence?: readonly string[];
  readonly data_availability_matrix?: Record<string, string>;
  readonly strategies?: {
    readonly bullish_cash?: MarketScenarioStrategyStatus;
    readonly bearish_cash?: MarketScenarioStrategyStatus;
    readonly sideways_cash?: MarketScenarioStrategyStatus;
    readonly futures?: MarketScenarioStrategyStatus;
    readonly options?: MarketScenarioStrategyStatus;
  };
  readonly order_execution_enabled?: boolean;
}

export interface HorizonCapabilitiesPayload {
  readonly INTRADAY?: { readonly status?: string; readonly reason?: string };
  readonly SWING?: { readonly status?: string; readonly reason?: string };
  readonly POSITIONAL?: { readonly status?: string; readonly reason?: string };
}

export interface TradePlanMissingEvidenceItem {
  readonly code: string;
  readonly label: string;
  readonly impact: string;
}

export interface SwingLongTradePlan {
  readonly strategy_id?: string;
  readonly strategy_label?: string;
  readonly production_enabled?: boolean;
  readonly decision?: RecommendationDecision | string;
  readonly setup_status?: 'READY' | 'APPROACHING' | 'BLOCKED' | 'INSUFFICIENT_DATA' | string;
  readonly setup_quality?: {
    readonly score?: number | null;
    readonly label?: string;
    readonly reason?: string;
    readonly is_probability?: boolean;
  };
  readonly entry?: {
    readonly status?: 'CONFIRMED' | 'PENDING' | 'UNAVAILABLE' | string;
    readonly reference_price?: number | null;
    readonly trigger?: string;
    readonly confirmations?: readonly string[];
  };
  readonly invalidation?: {
    readonly status?: 'AVAILABLE' | 'UNAVAILABLE' | string;
    readonly reference_level?: number | null;
    readonly condition?: string;
  };
  readonly stop_loss?: {
    readonly status?: string;
    readonly level?: number | null;
    readonly reason?: string;
  };
  readonly target?: {
    readonly status?: string;
    readonly level?: number | null;
    readonly exit_rule?: string;
    readonly reason?: string;
  };
  readonly risk_reward?: {
    readonly status?: string;
    readonly ratio?: number | null;
    readonly display?: string | null;
    readonly reason?: string;
  };
  readonly holding_horizon?: {
    readonly sessions?: number;
    readonly label?: string;
    readonly note?: string;
  };
  readonly supporting_evidence?: readonly string[];
  readonly blocking_evidence?: readonly string[];
  readonly missing_evidence?: readonly TradePlanMissingEvidenceItem[];
  readonly data_freshness?: string;
  readonly data_source?: string;
  readonly session_date?: string | null;
  readonly is_live?: boolean;
  readonly beginner_summary?: string;
  readonly explanation?: string;
  readonly order_execution_enabled?: boolean;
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
  readonly decision_reason_code?: string | null;
  readonly strategy_version?: string | null;
  readonly breakout_status?: string;
  readonly market_regime?: string;
  readonly entry_condition?: string | null;
  readonly invalidation_condition?: string | null;
  readonly stop_loss_reference?: number | null;
  readonly target_reference?: number | null;
  readonly risk_reward_ratio?: number | null;
  readonly trade_plan?: SwingLongTradePlan;
  readonly last_eod_close?: number | null;
  readonly daily_change_pct?: number | null;
  readonly turnover_cr?: number | null;
  readonly indicator_evidence?: {
    readonly above_20_sma?: boolean | null;
    readonly rs_vs_nifty_20d_pct?: number | null;
    readonly rs_vs_nifty_5d_pct?: number | null;
    readonly volume_ratio_vs_20d?: number | null;
    readonly delivery_pct?: number | null;
    readonly evidence_completeness_pct?: number | null;
  };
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
  readonly multi_horizon?: MultiHorizonEquityView;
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

export interface DecisionCohortMetrics {
  readonly cohort?: string;
  readonly status?: string;
  readonly total_signals?: number;
  readonly resolved_signals?: number;
  readonly unresolved_signals?: number;
  readonly win_rate_pct?: number | null;
  readonly avg_gross_return_pct?: number | null;
  readonly median_gross_return_pct?: number | null;
  readonly avg_net_return_pct?: number | null;
  readonly median_net_return_pct?: number | null;
  readonly profit_factor?: number | null;
  readonly profit_factor_status?: string;
  readonly unique_symbols?: number;
  readonly unique_signal_dates?: number;
  readonly note?: string | null;
}

export interface DecisionCohortsPayload {
  readonly methodology?: string;
  readonly buy_history_status?: string;
  readonly substitutes_watch_for_buy?: boolean;
  readonly unresolved_reasons?: Record<string, number>;
  readonly cohorts?: Record<string, DecisionCohortMetrics>;
}

export interface SameSymbolOverlapPayload {
  readonly total_trade_windows?: number;
  readonly unique_symbols?: number;
  readonly symbols_with_repeated_entries_count?: number;
  readonly overlapping_same_symbol_pairs_count?: number;
  readonly max_concurrent_same_symbol_windows?: number;
  readonly independence_warning?: string;
  readonly deduplicated_shadow_view?: {
    readonly methodology?: string;
    readonly trade_count?: number;
    readonly dropped_overlapping_count?: number;
    readonly win_rate_pct?: number | null;
    readonly avg_net_return_pct?: number | null;
    readonly median_net_return_pct?: number | null;
    readonly profit_factor?: number | null;
  };
}

export interface PortfolioSimulationPayload {
  readonly status?: string;
  readonly reason?: string;
  readonly methodology?: string;
  readonly capital_assumption?: string;
  readonly position_slot_limit?: number | null;
  readonly cost_bps_per_completed_trade?: number;
  readonly cost_application?: string;
  readonly max_simultaneous_positions?: number;
  readonly days_with_open_positions?: number;
  readonly total_calendar_sessions_covered?: number;
  readonly avg_exposure_utilization_pct?: number;
  readonly missing_price_marks?: number;
  readonly excluded_or_unresolved_trades?: number;
  readonly max_drawdown_pct?: number | null;
  readonly ending_equity_multiple?: number | null;
  readonly baseline_comparison?: {
    readonly sequential_trade_max_drawdown_pct?: number | null;
    readonly label?: string;
  };
  readonly disclosure?: string;
}

export interface SidewaysCounterfactualShadowPayload {
  readonly shadow_label?: string;
  readonly is_actual_buy_trade?: boolean;
  readonly disclaimer?: string;
  readonly status?: string;
  readonly total_sideways_candidates_evaluated?: number;
  readonly hypothetical_signals?: number;
  readonly resolved_signals?: number;
  readonly unresolved_signals?: number;
  readonly win_rate_pct?: number | null;
  readonly avg_gross_return_pct?: number | null;
  readonly median_gross_return_pct?: number | null;
  readonly avg_net_return_pct?: number | null;
  readonly median_net_return_pct?: number | null;
  readonly profit_factor?: number | null;
  readonly profit_factor_status?: string;
  readonly unique_symbols?: number;
  readonly unique_signal_dates?: number;
  readonly regime_coverage?: readonly string[];
}

export interface BuyReadinessFunnelStage {
  readonly stage_id: string;
  readonly label: string;
  readonly scope: 'UNIVERSE' | 'DATA_QUALITY' | 'STOCK_LEVEL' | 'MARKET_WIDE' | string;
  readonly entering_count: number;
  readonly passed_count: number;
  readonly blocked_count: number;
  readonly missing_or_insufficient_count: number;
  readonly missing_data_count?: number;
  readonly insufficient_history_count?: number;
  readonly denominator: number;
  readonly reason_code: string;
  readonly explanation: string;
}

export interface BuyReadinessFunnelPayload {
  readonly status: 'BUY_AVAILABLE' | 'NO_BUY_OPPORTUNITIES' | 'UNAVAILABLE' | string;
  readonly session_date?: string | null;
  readonly data_source?: string;
  readonly data_freshness?: DataFreshness | string;
  readonly market_regime?: string;
  readonly market_gate_open?: boolean;
  readonly market_gate_explanation?: string;
  readonly primary_reason_code?: string;
  readonly primary_explanation?: string;
  readonly universe_count?: number;
  readonly stock_buy_ready_count?: number;
  readonly final_buy_count?: number;
  readonly reconciliation_check?: {
    readonly mutually_exclusive_sum?: number;
    readonly universe_count?: number;
    readonly is_reconciled?: boolean;
  };
  readonly stages?: readonly BuyReadinessFunnelStage[];
  readonly overlapping_secondary_diagnostics?: {
    readonly label?: string;
    readonly note?: string;
    readonly missing_volume_evidence?: number;
    readonly missing_delivery_evidence?: number;
    readonly non_positive_rs_20d?: number;
    readonly volume_below_1_2x?: number;
    readonly counter_trend_confirmed_breakouts?: number;
  };
  readonly order_execution_enabled?: boolean;
}

export interface WalkforwardContextDiagnostics {
  readonly methodology?: string;
  readonly by_market_regime?: Record<string, unknown>;
  readonly by_breadth_regime?: Record<string, unknown>;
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
  readonly buy_readiness_funnel?: BuyReadinessFunnelPayload;
  readonly market_scenario?: MarketScenarioPayload;
  readonly horizon_capabilities?: HorizonCapabilitiesPayload;
  readonly decision_counts?: Record<string, number>;
  readonly buy_candidates?: readonly EquityRecommendationDetail[];
  readonly watch_candidates?: readonly EquityRecommendationDetail[];
  readonly rejected_samples?: readonly EquityRecommendationDetail[];
  readonly search_query?: string | null;
  readonly search_status?: 'FOUND' | 'NOT_IN_EVALUATED_UNIVERSE' | 'DATA_UNAVAILABLE' | string | null;
  readonly search_match_count?: number;
  readonly search_results?: readonly EquityRecommendationDetail[];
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
    readonly total_signals?: number;
    readonly resolved_trades?: number;
    readonly unresolved_or_excluded?: number;
    readonly win_rate_pct?: number;
    readonly avg_net_return_pct?: number;
    readonly profit_factor?: number | null;
    readonly max_drawdown_pct?: number;
    readonly overall_descriptive?: {
      readonly count?: number;
      readonly win_rate_pct?: number | null;
      readonly avg_net_return_pct?: number | null;
      readonly profit_factor?: number | null;
      readonly max_drawdown_pct?: number | null;
    } | null;
    readonly archive_provenance?: {
      readonly session_count?: number | null;
      readonly earliest_session?: string | null;
      readonly latest_session?: string | null;
      readonly benchmark?: string | null;
      readonly archive_source?: string | null;
    } | null;
    readonly decision_cohorts?: DecisionCohortsPayload;
    readonly same_symbol_overlap?: SameSymbolOverlapPayload;
    readonly portfolio_simulation?: PortfolioSimulationPayload;
    readonly sideways_counterfactual_shadow?: SidewaysCounterfactualShadowPayload;
    readonly context_diagnostics?: WalkforwardContextDiagnostics;
  } | null;
  readonly order_execution_enabled: boolean;
}

export interface ScanVetoItem {
  readonly symbol: string;
  readonly name?: string | null;
  readonly veto_reasons?: readonly string[];
  readonly decision?: string;
}
