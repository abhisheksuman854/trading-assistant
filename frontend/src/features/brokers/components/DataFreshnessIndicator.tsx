import { StatusIndicator } from '../../../components/shared';
import type { BadgeVariant } from '../../../components/ui';
import type { DataFreshness } from '../../../types';

export interface DataFreshnessIndicatorProps {
  readonly freshness: DataFreshness | string | null | undefined;
  readonly ageSeconds?: number | null;
  readonly showDescription?: boolean;
}

interface FreshnessPresentation {
  readonly label: string;
  readonly variant: BadgeVariant;
  readonly description: string;
}

export function getFreshnessPresentation(freshness: DataFreshness | string | null | undefined): FreshnessPresentation {
  const code = String(freshness || 'UNAVAILABLE').toUpperCase();
  if (code === 'LIVE' || code === 'FRESH') {
    return {
      label: 'Fresh',
      variant: 'success',
      description: 'Recent data is available.',
    };
  }
  if (code === 'STALE') {
    return {
      label: 'Stale',
      variant: 'warning',
      description: 'Data is older than the permitted freshness window.',
    };
  }
  if (code === 'HISTORICAL_EOD') {
    return {
      label: 'Historical EOD',
      variant: 'info',
      description: 'Last available end-of-day data is being displayed.',
    };
  }
  if (code === 'UNAVAILABLE') {
    return {
      label: 'Unavailable',
      variant: 'neutral',
      description: 'No live market data is currently available.',
    };
  }
  return {
    label: 'Unknown',
    variant: 'neutral',
    description: 'Data freshness could not be verified.',
  };
}

export function DataFreshnessIndicator({
  freshness,
  ageSeconds,
  showDescription = false,
}: DataFreshnessIndicatorProps) {
  const info = getFreshnessPresentation(freshness);
  const ageSuffix = typeof ageSeconds === 'number' && Number.isFinite(ageSeconds) ? ` (${Math.round(ageSeconds)}s)` : '';

  return (
    <span className="inline-flex flex-wrap items-center gap-1.5" title={info.description}>
      <StatusIndicator label={`${info.label}${ageSuffix}`} variant={info.variant} />
      {showDescription && <span className="text-[11px] text-text-secondary">{info.description}</span>}
    </span>
  );
}
