import type { HTMLAttributes, ReactNode } from 'react';
import { cn } from '../../utils/cn';

export interface CardProps extends HTMLAttributes<HTMLDivElement> {
  readonly subtle?: boolean;
  readonly children: ReactNode;
}

export function Card({ subtle = false, className, children, ...rest }: CardProps) {
  return (
    <div
      className={cn(
        'rounded-xl border border-border p-4',
        subtle ? 'bg-surface-subtle' : 'bg-surface',
        className,
      )}
      {...rest}
    >
      {children}
    </div>
  );
}
