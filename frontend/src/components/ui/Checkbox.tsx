import type { InputHTMLAttributes } from 'react';
import { cn } from '../../utils/cn';

export interface CheckboxProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'type'> {
  readonly label?: string;
}

export function Checkbox({ label, id, className, ...rest }: CheckboxProps) {
  return (
    <label htmlFor={id} className="inline-flex items-center gap-2 text-xs text-text-primary cursor-pointer select-none">
      <input
        id={id}
        type="checkbox"
        className={cn(
          'h-3.5 w-3.5 rounded border border-border-strong bg-surface accent-brand focus-visible:outline-2 focus-visible:outline-info',
          className,
        )}
        {...rest}
      />
      {label && <span>{label}</span>}
    </label>
  );
}
