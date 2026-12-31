export interface FeatureFlags {
  readonly enableDynamicSymbolSubscriptions: boolean;
  readonly enableBrokerSelection: boolean;
  readonly enableNiftyRecommendations: boolean;
  readonly enableEquityRecommendations: boolean;
  readonly enableOpportunityLifecycle: boolean;
}

export const featureFlags: FeatureFlags = {
  enableDynamicSymbolSubscriptions: true,
  enableBrokerSelection: true,
  enableNiftyRecommendations: true,
  enableEquityRecommendations: true,
  enableOpportunityLifecycle: true,
};
