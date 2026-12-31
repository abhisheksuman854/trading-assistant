import { StatusIndicator } from '../../../components/shared';
import type { BadgeVariant } from '../../../components/ui';

export interface OpportunityDecisionBadgeProps {
  readonly decision: string;
  readonly showDescription?: boolean;
}

interface DecisionMeta {
  readonly label: string;
  readonly variant: BadgeVariant;
  readonly description: string;
}

export function getDecisionMeta(decision: string): DecisionMeta {
  const code = decision.toUpperCase();
  switch (code) {
    case 'BUY':
      return {
        label: 'BUY',
        variant: 'success',
        description:
          'Backend has identified a candidate meeting its configured entry-readiness conditions. This is not a guaranteed profitable trade.',
      };
    case 'WATCH':
      return {
        label: 'WATCH',
        variant: 'info',
        description: 'Worth monitoring, but one or more conditions are not yet satisfied.',
      };
    case 'NO_TRADE':
      return {
        label: 'NO_TRADE',
        variant: 'warning',
        description: 'Current evidence does not justify a trade.',
      };
    case 'INSUFFICIENT_DATA':
    case 'INSUFFICIENT_HISTORY':
      return {
        label: code,
        variant: 'neutral',
        description: 'There is not enough reliable information to evaluate the setup.',
      };
    case 'UNAVAILABLE':
    default:
      return {
        label: 'UNAVAILABLE',
        variant: 'neutral',
        description: 'Required data or calculation is unavailable.',
      };
  }
}

export function OpportunityDecisionBadge({
  decision,
  showDescription = false,
}: OpportunityDecisionBadgeProps) {
  const meta = getDecisionMeta(decision);
  return (
    <div className="inline-flex flex-col gap-0.5" title={meta.description}>
      <StatusIndicator label={meta.label} variant={meta.variant} />
      {showDescription && (
        <span className="text-[11px] text-text-secondary">{meta.description}</span>
      )}
    </div>
  );
}
