export type LifecycleState =
  | 'DEVELOPING'
  | 'CONFIRMED'
  | 'WEAKENING'
  | 'INVALIDATED'
  | 'INSUFFICIENT_DATA'
  | 'UNAVAILABLE';

export interface OpportunityLifecycleAssessment {
  readonly symbol: string;
  readonly lifecycle_state: LifecycleState | string;
  readonly priority_score?: number | null;
  readonly priority_group?: string | null;
  readonly setup_progression?: string;
  readonly decision_timing?: Record<string, unknown>;
  readonly [key: string]: unknown;
}

export interface OpportunityLifecycleResponse {
  readonly status?: string;
  readonly reason?: string;
  readonly archive_source?: string;
  readonly data_source?: string;
  readonly data_freshness?: string;
  readonly session_date?: string | null;
  readonly market_regime?: string;
  readonly total_assessed: number;
  readonly matched_count: number;
  readonly returned_count: number;
  readonly limit: number;
  readonly offset: number;
  readonly state_counts: Record<string, number>;
  readonly assessments: readonly OpportunityLifecycleAssessment[];
  readonly order_execution_enabled: boolean;
}
