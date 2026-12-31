import { Badge, type BadgeVariant } from '../ui';

export interface StatusIndicatorProps {
  readonly label: string;
  readonly variant?: BadgeVariant;
}

export function StatusIndicator({ label, variant = 'neutral' }: StatusIndicatorProps) {
  return <Badge variant={variant}>{label}</Badge>;
}
