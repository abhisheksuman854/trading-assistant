import { StatusIndicator } from '../../../components/shared';
import type { BadgeVariant } from '../../../components/ui';

export interface OpportunityProgressionIndicatorProps {
  readonly lifecycleState: string;
  readonly progressionState: string;
  readonly showExplanation?: boolean;
}

function lifecycleVariant(state: string): BadgeVariant {
  const s = state.toUpperCase();
  if (s === 'CONFIRMED') return 'success';
  if (s === 'DEVELOPING') return 'info';
  if (s === 'WEAKENING') return 'warning';
  if (s === 'INVALIDATED') return 'danger';
  return 'neutral';
}

function progressionVariant(state: string): BadgeVariant {
  const s = state.toUpperCase();
  if (s === 'IMPROVING') return 'success';
  if (s === 'DETERIORATING') return 'warning';
  if (s === 'INVALIDATED') return 'danger';
  if (s === 'UNCHANGED') return 'info';
  return 'neutral';
}

export function getLifecycleExplanation(state: string): string {
  switch (state.toUpperCase()) {
    case 'DEVELOPING':
      return 'Setup is forming; entry conditions are not yet satisfied.';
    case 'CONFIRMED':
      return 'Configured confirmation criteria are met; not a guarantee of profitability.';
    case 'WEAKENING':
      return 'Supporting evidence is deteriorating.';
    case 'INVALIDATED':
      return 'Setup thesis is no longer valid under backend rules.';
    case 'INSUFFICIENT_DATA':
      return 'Insufficient historical data to evaluate lifecycle.';
    default:
      return 'Lifecycle state is unavailable.';
  }
}

export function OpportunityProgressionIndicator({
  lifecycleState,
  progressionState,
  showExplanation = false,
}: OpportunityProgressionIndicatorProps) {
  const lc = lifecycleState.toUpperCase();
  const prog = progressionState.toUpperCase();

  return (
    <div className="inline-flex flex-col gap-1" title={getLifecycleExplanation(lc)}>
      <div className="flex flex-wrap items-center gap-1">
        <StatusIndicator label={lc} variant={lifecycleVariant(lc)} />
        <StatusIndicator label={prog} variant={progressionVariant(prog)} />
      </div>
      {showExplanation && (
        <span className="text-[11px] text-text-secondary">{getLifecycleExplanation(lc)}</span>
      )}
    </div>
  );
}
