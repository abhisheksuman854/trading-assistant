import type { ReactNode } from 'react';
import { cn } from '../../utils/cn';

export interface FilterBarProps {
  readonly children: ReactNode;
  readonly className?: string;
}

export function FilterBar({ children, className }: FilterBarProps) {
  return (
    <div className={cn('flex flex-wrap items-center gap-2', className)}>
      {children}
    </div>
  );
}
