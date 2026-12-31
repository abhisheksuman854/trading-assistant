import { StatusIndicator } from '../../../components/shared';
import type { BadgeVariant } from '../../../components/ui';

export interface MarketSessionStatusProps {
  readonly marketSession: string | null | undefined;
  readonly exchangeSessionDate: string | null | undefined;
}

interface SessionPresentation {
  readonly label: string;
  readonly code: string;
  readonly variant: BadgeVariant;
  readonly detail: string;
}

export function getMarketSessionPresentation(session: string | null | undefined): SessionPresentation {
  const code = String(session || 'UNKNOWN').toUpperCase();
  switch (code) {
    case 'PRE_OPEN':
      return {
        label: 'Pre-market',
        code,
        variant: 'info',
        detail: 'NSE pre-open session is active.',
      };
    case 'REGULAR_MARKET_HOURS':
      return {
        label: 'Market is open',
        code,
        variant: 'success',
        detail: 'Regular NSE trading session is active.',
      };
    case 'POST_MARKET_PRE_EOD':
      return {
        label: 'Market closed (awaiting EOD)',
        code,
        variant: 'info',
        detail: 'Trading closed; end-of-day archive synchronization pending.',
      };
    case 'MARKET_CLOSED':
      return {
        label: 'Market closed',
        code,
        variant: 'neutral',
        detail: 'Outside regular NSE trading hours.',
      };
    case 'WEEKEND_OR_HOLIDAY':
      return {
        label: 'Market closed (Holiday / Weekend)',
        code,
        variant: 'neutral',
        detail: 'Exchange is closed for a weekend or market holiday.',
      };
    default:
      return {
        label: 'UNKNOWN',
        code: 'UNKNOWN',
        variant: 'neutral',
        detail: 'Backend did not report a verified market session state.',
      };
  }
}

export function MarketSessionStatus({
  marketSession,
  exchangeSessionDate,
}: MarketSessionStatusProps) {
  const info = getMarketSessionPresentation(marketSession);

  return (
    <div
      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-surface/60 px-3 py-2 text-xs"
      aria-label="Market Session Status"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-semibold text-text-primary">Market Session:</span>
        <StatusIndicator label={info.label} variant={info.variant} />
        <span className="text-[11px] text-text-secondary">{info.detail}</span>
      </div>
      <div className="flex flex-wrap items-center gap-3 font-mono text-[11px] text-text-secondary">
        <span>Exchange date: {exchangeSessionDate ?? 'Unavailable'}</span>
        <span>Timezone: Asia/Kolkata (IST)</span>
      </div>
    </div>
  );
}
