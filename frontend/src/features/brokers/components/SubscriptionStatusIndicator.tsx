import { StatusIndicator } from '../../../components/shared';
import type { BadgeVariant } from '../../../components/ui';
import type { SubscriptionLifecycleState } from '../../../types';

export interface SubscriptionStatusIndicatorProps {
  readonly state: SubscriptionLifecycleState | string | null | undefined;
}

interface SubscriptionPresentation {
  readonly label: string;
  readonly variant: BadgeVariant;
  readonly description: string;
}

export function getSubscriptionPresentation(
  state: SubscriptionLifecycleState | string | null | undefined,
): SubscriptionPresentation {
  const code = String(state || 'NOT_REQUESTED').toUpperCase();
  switch (code) {
    case 'LIVE_DATA_READY':
      return {
        label: 'Subscribed (Live)',
        variant: 'success',
        description: 'Subscribed and receiving fresh live updates.',
      };
    case 'LIVE_DATA_STALE':
      return {
        label: 'Subscribed (Stale)',
        variant: 'warning',
        description: 'Subscribed, but latest tick is older than the freshness window.',
      };
    case 'QUEUED':
      return {
        label: 'Queued',
        variant: 'info',
        description: 'Subscription request is queued.',
      };
    case 'SUBSCRIPTION_PENDING':
      return {
        label: 'Pending',
        variant: 'info',
        description: 'Waiting for broker subscription acknowledgement.',
      };
    case 'SUBSCRIPTION_ACKNOWLEDGED':
      return {
        label: 'Acknowledged',
        variant: 'info',
        description: 'Broker acknowledged subscription.',
      };
    case 'WAITING_FOR_FIRST_TICK':
      return {
        label: 'Waiting for tick',
        variant: 'info',
        description: 'Subscribed and waiting for first market tick.',
      };
    case 'SUBSCRIPTION_REJECTED':
      return {
        label: 'Rejected',
        variant: 'danger',
        description: 'Broker rejected the subscription request.',
      };
    case 'RATE_LIMITED':
      return {
        label: 'Rate limited',
        variant: 'warning',
        description: 'Subscription throttled by broker rate limits.',
      };
    case 'TOKEN_UNAVAILABLE':
      return {
        label: 'Token unavailable',
        variant: 'warning',
        description: 'Instrument token could not be resolved for this broker.',
      };
    case 'AUTHENTICATION_REQUIRED':
      return {
        label: 'Auth required',
        variant: 'warning',
        description: 'Broker authentication is required before subscribing.',
      };
    case 'CONNECTION_LOST':
      return {
        label: 'Connection lost',
        variant: 'danger',
        description: 'WebSocket connection was lost.',
      };
    case 'CAPABILITY_UNAVAILABLE':
      return {
        label: 'Unavailable',
        variant: 'neutral',
        description: 'Selected broker does not support streaming subscriptions.',
      };
    case 'NOT_REQUESTED':
    case 'SYMBOL_NOT_SUBSCRIBED':
    default:
      return {
        label: 'Not subscribed',
        variant: 'neutral',
        description: 'This symbol is not currently receiving subscribed live updates.',
      };
  }
}

export function SubscriptionStatusIndicator({ state }: SubscriptionStatusIndicatorProps) {
  const info = getSubscriptionPresentation(state);
  return (
    <span className="inline-flex items-center" title={`${info.description} (${String(state || 'NOT_REQUESTED')})`}>
      <StatusIndicator label={info.label} variant={info.variant} />
    </span>
  );
}
