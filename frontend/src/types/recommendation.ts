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
  readonly provenance: string;
  readonly score?: number;
  readonly setup_progression?: string;
  readonly [key: string]: unknown;
}

export interface EquityRecommendationsResponse {
  readonly archive_source?: string;
  readonly session_date?: string | null;
  readonly counts?: Record<string, number>;
  readonly recommendations: readonly EquityRecommendationItem[];
  readonly walkforward?: Record<string, unknown> | null;
  readonly order_execution_enabled: boolean;
}
