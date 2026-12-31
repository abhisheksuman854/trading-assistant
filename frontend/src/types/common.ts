export type ThemeMode = 'dark' | 'light';
export type UxMode = 'beginner' | 'advanced';

export type WorkspaceId =
  | 'overview'
  | 'screener'
  | 'analysis'
  | 'opportunities'
  | 'research'
  | 'health';

export type TabId =
  | 'intelligence'
  | 'personal-watchlist'
  | 'watchlist'
  | 'charts'
  | 'scanner'
  | 'brokers'
  | 'setup'
  | 'shortlist'
  | 'vetoed'
  | 'options'
  | 'verifier'
  | 'research'
  | 'fundamentals'
  | 'positions'
  | 'ledger';

export type DataFreshness =
  | 'LIVE'
  | 'FRESH'
  | 'STALE'
  | 'HISTORICAL_EOD'
  | 'UNAVAILABLE'
  | 'UNKNOWN';

export type MarketSession =
  | 'PRE_OPEN'
  | 'REGULAR_MARKET_HOURS'
  | 'POST_MARKET_PRE_EOD'
  | 'MARKET_CLOSED'
  | 'WEEKEND_OR_HOLIDAY';

export type AsyncStatus = 'idle' | 'loading' | 'success' | 'error';
