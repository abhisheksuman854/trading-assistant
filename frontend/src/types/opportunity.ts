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
  readonly priority_score?: number;
  readonly priority_group?: string;
  readonly setup_progression?: string;
  readonly decision_timing?: Record<string, unknown>;
  readonly [key: string]: unknown;
}

export interface OpportunityLifecycleResponse {
  readonly archive_source?: string;
  readonly session_date?: string | null;
  readonly total_assessed: number;
  readonly matched_count: number;
  readonly returned_count: number;
  readonly limit: number;
  readonly offset: number;
  readonly state_counts: Record<string, number>;
  readonly assessments: readonly OpportunityLifecycleAssessment[];
  readonly order_execution_enabled: boolean;
}
