import type { ReactNode, TableHTMLAttributes } from 'react';
import { cn } from '../../utils/cn';

export interface TableProps extends TableHTMLAttributes<HTMLTableElement> {
  readonly children: ReactNode;
}

export function Table({ className, children, ...rest }: TableProps) {
  return (
    <div className="overflow-x-auto">
      <table className={cn('w-full text-left text-xs tabular-nums', className)} {...rest}>
        {children}
      </table>
    </div>
  );
}
