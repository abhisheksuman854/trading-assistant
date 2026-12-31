import type { ReactNode } from 'react';
import { Table } from '../ui';
import { EmptyState } from './EmptyState';

export interface DataTableColumn<T> {
  readonly key: string;
  readonly header: string;
  readonly align?: 'left' | 'right';
  readonly render: (row: T) => ReactNode;
}

export interface DataTableProps<T> {
  readonly columns: readonly DataTableColumn<T>[];
  readonly rows: readonly T[];
  readonly rowKey: (row: T, index: number) => string;
  readonly emptyTitle?: string;
  readonly emptyDescription?: string;
}

export function DataTable<T>({
  columns,
  rows,
  rowKey,
  emptyTitle = 'No rows available',
  emptyDescription,
}: DataTableProps<T>) {
  if (rows.length === 0) {
    return <EmptyState title={emptyTitle} description={emptyDescription} />;
  }

  return (
    <Table>
      <thead className="text-[10px] uppercase text-text-secondary">
        <tr>
          {columns.map((col) => (
            <th key={col.key} className={col.align === 'right' ? 'py-1.5 pl-2 text-right' : 'py-1.5 pr-2'}>
              {col.header}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, idx) => (
          <tr key={rowKey(row, idx)} className="border-t border-border hover:bg-surface-hover/50">
            {columns.map((col) => (
              <td key={col.key} className={col.align === 'right' ? 'py-1.5 pl-2 text-right' : 'py-1.5 pr-2'}>
                {col.render(row)}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </Table>
  );
}
