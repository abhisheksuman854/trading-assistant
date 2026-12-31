import type { ReactNode } from 'react';
import { Card } from '../ui';

export interface EmptyStateProps {
  readonly title: string;
  readonly description?: string;
  readonly action?: ReactNode;
}

export function EmptyState({ title, description, action }: EmptyStateProps) {
  return (
    <Card subtle className="space-y-2 text-center">
      <p className="text-xs font-semibold text-text-primary">{title}</p>
      {description && <p className="text-xs text-text-secondary">{description}</p>}
      {action && <div className="pt-1">{action}</div>}
    </Card>
  );
}
