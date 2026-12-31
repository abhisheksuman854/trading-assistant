import { cn } from '../../utils/cn';

export interface PriceDisplayProps {
  readonly value: number | null | undefined;
  readonly currencySymbol?: string;
  readonly fallbackLabel?: string;
  readonly decimals?: number;
  readonly className?: string;
}

export function PriceDisplay({
  value,
  currencySymbol = '₹',
  fallbackLabel = 'UNAVAILABLE',
  decimals = 2,
  className,
}: PriceDisplayProps) {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return <span className={cn('font-mono text-text-muted', className)}>{fallbackLabel}</span>;
  }
  const formatted = value.toLocaleString('en-IN', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  return (
    <span className={cn('font-mono text-text-primary tabular-nums', className)}>
      {currencySymbol}
      {formatted}
    </span>
  );
}
