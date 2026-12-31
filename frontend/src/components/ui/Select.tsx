import type { SelectHTMLAttributes, ReactNode } from 'react';
import { cn } from '../../utils/cn';

export interface SelectOption {
  readonly value: string;
  readonly label: string;
  readonly disabled?: boolean;
}

export interface SelectProps extends SelectHTMLAttributes<HTMLSelectElement> {
  readonly options?: readonly SelectOption[];
  readonly children?: ReactNode;
}

export function Select({ options, children, className, ...rest }: SelectProps) {
  return (
    <select
      className={cn(
        'rounded-lg border border-border-strong bg-surface px-2.5 py-1.5 text-xs text-text-primary focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-info disabled:opacity-50',
        className,
      )}
      {...rest}
    >
      {options
        ? options.map((opt) => (
            <option key={opt.value} value={opt.value} disabled={opt.disabled}>
              {opt.label}
            </option>
          ))
        : children}
    </select>
  );
}
