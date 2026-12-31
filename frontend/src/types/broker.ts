import type { DataFreshness, MarketSession } from './common';

export type ProviderId = 'angel_one' | 'groww' | 'zerodha';

export type ConnectionState =
  | 'NOT_CONFIGURED'
  | 'AUTH_REQUIRED'
  | 'AUTHENTICATED'
  | 'CONNECTED'
  | 'DISCONNECTED'
  | 'ERROR';

export type CapabilityState =
  | 'SUPPORTED'
  | 'UNSUPPORTED'
  | 'NOT_CONFIGURED'
  | 'NOT_VERIFIED'
  | 'UNAVAILABLE';

export interface BrokerProviderStatus {
  readonly provider_id: ProviderId | string;
  readonly display_name: string;
  readonly connection_state: ConnectionState | string;
  readonly authenticated: boolean;
  readonly data_connected: boolean;
  readonly read_only: boolean;
  readonly last_authenticated_at?: string | null;
  readonly last_known_data_timestamp?: string | null;
  readonly reason?: string | null;
  readonly capabilities: Record<string, CapabilityState | string>;
  readonly diagnostics?: Record<string, unknown>;
}

export interface HistoricalFallbackInfo {
  readonly source: string;
  readonly archive_source: string;
  readonly exchange_session_date: string | null;
  readonly data_freshness: DataFreshness | string;
  readonly synced_for_today: boolean;
}

export interface MarketDataRoutingStatus {
  readonly selected_broker: ProviderId | string | null;
  readonly selected_broker_display?: string;
  readonly authenticated: boolean;
  readonly live_data_capability: string;
  readonly live_data_readiness?: string;
  readonly live_data_readiness_detail?: {
    readonly plain_english?: string;
    readonly [key: string]: unknown;
  };
  readonly market_session: MarketSession | string;
  readonly active_live_source: string | null;
  readonly live_available: boolean;
  readonly freshness_state: DataFreshness | string;
  readonly latest_observation_timestamp: string | null;
  readonly exchange_session_date: string | null;
  readonly unavailable_reason: string | null;
  readonly historical_fallback: HistoricalFallbackInfo;
  readonly cross_broker_fallback_used: boolean;
  readonly order_execution_enabled: boolean;
}

export interface BrokersStatusResponse {
  readonly order_execution_enabled: boolean;
  readonly read_only: boolean;
  readonly evaluated_at_utc?: string;
  readonly providers: readonly BrokerProviderStatus[];
  readonly preferences: Record<string, string | null>;
  readonly preference_eligibility?: Record<string, Record<string, unknown>>;
  readonly market_data_routing?: {
    readonly status: MarketDataRoutingStatus;
    readonly capability_matrix: Record<string, Record<string, unknown>>;
  };
}

export type SymbolCoverageState =
  | 'LIVE_DATA_READY'
  | 'LIVE_DATA_STALE'
  | 'LIVE_DATA_UNAVAILABLE'
  | 'AUTHENTICATION_REQUIRED'
  | 'SYMBOL_NOT_SUPPORTED'
  | 'SYMBOL_NOT_SUBSCRIBED'
  | 'WAITING_FOR_FIRST_TICK'
  | 'INSUFFICIENT_MARKET_DATA';

export type SubscriptionLifecycleState =
  | 'NOT_REQUESTED'
  | 'QUEUED'
  | 'TOKEN_UNAVAILABLE'
  | 'SUBSCRIPTION_PENDING'
  | 'SUBSCRIPTION_ACKNOWLEDGED'
  | 'WAITING_FOR_FIRST_TICK'
  | 'LIVE_DATA_READY'
  | 'LIVE_DATA_STALE'
  | 'SUBSCRIPTION_REJECTED'
  | 'RATE_LIMITED'
  | 'CAPABILITY_UNAVAILABLE'
  | 'AUTHENTICATION_REQUIRED'
  | 'CONNECTION_LOST';

export interface SymbolCoverageItem {
  readonly symbol: string;
  readonly exchange: string;
  readonly selected_broker: string | null;
  readonly coverage_state: SymbolCoverageState | string;
  readonly broker_capability: string;
  readonly subscription_status: string;
  readonly subscription_lifecycle_state?: SubscriptionLifecycleState | string;
  readonly user_requested?: boolean;
  readonly token_mapping_valid: boolean;
  readonly last_observation_timestamp: string | null;
  readonly exchange_timestamp: string | null;
  readonly observation_freshness: DataFreshness | string;
  readonly age_seconds: number | null;
  readonly data_source: string;
  readonly live_ready: boolean;
  readonly historical_eod_session: string | null;
  readonly unavailable_reason: string | null;
  readonly cross_broker_fallback_used: boolean;
  readonly order_execution_enabled: boolean;
}

export interface SymbolCoverageSummary {
  readonly total: number;
  readonly live_ready: number;
  readonly waiting: number;
  readonly unsupported: number;
  readonly auth_required: number;
  readonly stale_or_unavailable: number;
}

export interface SubscriptionItem {
  readonly broker_id: string;
  readonly exchange: string;
  readonly symbol: string;
  readonly token: string | null;
  readonly is_index: boolean;
  readonly state: SubscriptionLifecycleState | string;
  readonly freshness_state: DataFreshness | string;
  readonly reason: string | null;
  readonly last_observation_timestamp: string | null;
  readonly exchange_timestamp: string | null;
  readonly last_price: number | null;
  readonly age_seconds: number | null;
  readonly live_ready: boolean;
}

export interface SubscriptionsResponse {
  readonly selected_broker: string | null;
  readonly queue_capacity: number;
  readonly total_tracked: number;
  readonly active_count: number;
  readonly broker_subscription_limit: number;
  readonly subscriptions: readonly SubscriptionItem[];
  readonly cross_broker_fallback_used: boolean;
  readonly auto_subscribe_enabled: boolean;
  readonly read_only: boolean;
  readonly order_execution_enabled: boolean;
}

export interface SymbolCoverageResponse {
  readonly selected_broker: string | null;
  readonly market_session: string;
  readonly historical_eod_session: string | null;
  readonly summary: SymbolCoverageSummary;
  readonly symbols: readonly SymbolCoverageItem[];
  readonly subscription_queue?: SubscriptionsResponse;
  readonly cross_broker_fallback_used: boolean;
  readonly auto_broker_auth: boolean;
  readonly read_only: boolean;
  readonly order_execution_enabled: boolean;
}

export interface SubscriptionActionResultItem {
  readonly symbol: string;
  readonly exchange: string;
  readonly token?: string | null;
  readonly correlation_id?: string | null;
  readonly state: SubscriptionLifecycleState | string;
  readonly reason: string | null;
  readonly deduplicated?: boolean;
}

export interface SubscriptionActionResponse {
  readonly ok: boolean;
  readonly selected_broker: string | null;
  readonly state?: string;
  readonly reason?: string;
  readonly results?: readonly SubscriptionActionResultItem[];
  readonly unsubscribed?: readonly string[];
  readonly preserved_baseline?: readonly string[];
  readonly queue?: SubscriptionsResponse;
  readonly cross_broker_fallback_used: boolean;
  readonly order_execution_enabled?: boolean;
}
