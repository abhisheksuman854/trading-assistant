import { StatusIndicator } from '../../../components/shared';
import type { BadgeVariant } from '../../../components/ui';

export interface RecommendationDecisionBadgeProps {
  readonly decision: string;
  readonly showDescription?: boolean;
}

interface DecisionPresentation {
  readonly label: string;
  readonly variant: BadgeVariant;
  readonly description: string;
}

export function getRecommendationDecisionInfo(decision: string): DecisionPresentation {
  const code = String(decision || 'UNAVAILABLE').toUpperCase();
  switch (code) {
    case 'BUY':
      return {
        label: 'BUY',
        variant: 'success',
        description: 'Configured entry conditions are satisfied. Not a guarantee of profit.',
      };
    case 'SELL':
      return {
        label: 'SELL',
        variant: 'danger',
        description: 'Bearish/exit conditions are satisfied under backend rules.',
      };
    case 'WATCH':
      return {
        label: 'WATCH',
        variant: 'info',
        description: 'Worth monitoring, but one or more entry conditions are not yet met.',
      };
    case 'NO_TRADE':
      return {
        label: 'NO_TRADE',
        variant: 'warning',
        description: 'Current evidence does not justify taking a trade.',
      };
    case 'VETOED':
      return {
        label: 'VETOED',
        variant: 'danger',
        description: 'Blocked by Gatekeeper risk, regime, or data-readiness rules.',
      };
    case 'INSUFFICIENT_DATA':
    case 'INSUFFICIENT_HISTORY':
      return {
        label: code,
        variant: 'neutral',
        description: 'Not enough reliable historical data to evaluate this setup.',
      };
    case 'UNAVAILABLE':
    default:
      return {
        label: 'UNAVAILABLE',
        variant: 'neutral',
        description: 'Required market data or calculation is currently unavailable.',
      };
  }
}

export function RecommendationDecisionBadge({
  decision,
  showDescription = false,
}: RecommendationDecisionBadgeProps) {
  const info = getRecommendationDecisionInfo(decision);
  return (
    <div className="inline-flex flex-col gap-0.5" title={info.description}>
      <StatusIndicator label={info.label} variant={info.variant} />
      {showDescription && <span className="text-[11px] text-text-secondary">{info.description}</span>}
    </div>
  );
}
