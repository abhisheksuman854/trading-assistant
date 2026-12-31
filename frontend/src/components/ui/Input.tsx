import type { InputHTMLAttributes } from 'react';
import { cn } from '../../utils/cn';

export type InputSize = 'sm' | 'md';

export interface InputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'size'> {
  readonly inputSize?: InputSize;
  readonly error?: string | null;
}

const SIZE_CLASSES: Record<InputSize, string> = {
  sm: 'px-2.5 py-1 text-xs rounded-md',
  md: 'px-3 py-1.5 text-xs rounded-lg',
};

export function Input({ inputSize = 'md', error, className, ...rest }: InputProps) {
  return (
    <input
      aria-invalid={error ? 'true' : undefined}
      className={cn(
        'w-full border bg-surface text-text-primary placeholder:text-text-muted focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-info disabled:opacity-50',
        error ? 'border-danger' : 'border-border-strong',
        SIZE_CLASSES[inputSize],
        className,
      )}
      {...rest}
    />
  );
}
