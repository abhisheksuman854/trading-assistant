import { useState, type ReactNode } from 'react';
import { cn } from '../../utils/cn';

export interface TooltipProps {
  readonly content: string;
  readonly children: ReactNode;
  readonly className?: string;
}

export function Tooltip({ content, children, className }: TooltipProps) {
  const [visible, setVisible] = useState(false);

  return (
    <span
      className={cn('relative inline-flex items-center', className)}
      onMouseEnter={() => setVisible(true)}
      onMouseLeave={() => setVisible(false)}
      onFocus={() => setVisible(true)}
      onBlur={() => setVisible(false)}
    >
      {children}
      {visible && (
        <span
          role="tooltip"
          className="pointer-events-none absolute bottom-full left-1/2 z-40 mb-1.5 -translate-x-1/2 whitespace-nowrap rounded border border-border-strong bg-surface-subtle px-2 py-1 text-[11px] text-text-primary shadow-md"
        >
          {content}
        </span>
      )}
    </span>
  );
}
