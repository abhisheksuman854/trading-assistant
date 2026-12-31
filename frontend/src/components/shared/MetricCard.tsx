import type { ReactNode } from 'react';
import { cn } from '../../utils/cn';
import { Card } from '../ui';

export interface MetricCardProps {
  readonly label: string;
  readonly value: ReactNode;
  readonly detail?: ReactNode;
  readonly className?: string;
}

export function MetricCard({ label, value, detail, className }: MetricCardProps) {
  return (
    <Card subtle className={cn('space-y-1 p-3', className)}>
      <div className="text-[11px] font-semibold uppercase tracking-wide text-text-secondary">{label}</div>
      <div className="font-mono text-sm font-bold text-text-primary tabular-nums">{value}</div>
      {detail && <div className="text-[11px] text-text-muted">{detail}</div>}
    </Card>
  );
}
