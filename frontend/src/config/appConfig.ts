import { DEFAULT_API_TIMEOUT_MS } from './apiConfig';
import { environment } from './environment';
import { featureFlags } from './featureFlags';

export const appConfig = {
  appName: 'TradeLens AI',
  orderExecutionEnabled: false as const,
  readOnly: true as const,
  defaultScanIntervalMs: 5_000,
  defaultApiTimeoutMs: DEFAULT_API_TIMEOUT_MS,
  maxSymbolSubscriptionBatch: 20,
  environment,
  featureFlags,
} as const;
