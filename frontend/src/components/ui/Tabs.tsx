import { cn } from '../../utils/cn';

export interface TabItem<T extends string = string> {
  readonly id: T;
  readonly label: string;
  readonly disabled?: boolean;
}

export interface TabsProps<T extends string = string> {
  readonly items: readonly TabItem<T>[];
  readonly activeId: T;
  readonly onChange: (id: T) => void;
  readonly ariaLabel?: string;
  readonly className?: string;
}

export function Tabs<T extends string = string>({
  items,
  activeId,
  onChange,
  ariaLabel = 'Tabs',
  className,
}: TabsProps<T>) {
  return (
    <div role="tablist" aria-label={ariaLabel} className={cn('inline-flex flex-wrap gap-1 rounded-lg border border-border bg-surface-subtle p-1', className)}>
      {items.map((item, idx) => {
        const active = item.id === activeId;
        return (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={active}
            disabled={item.disabled}
            onClick={() => onChange(item.id)}
            onKeyDown={(ev) => {
              if (ev.key === 'ArrowRight') {
                const next = items[(idx + 1) % items.length];
                if (next && !next.disabled) onChange(next.id);
              } else if (ev.key === 'ArrowLeft') {
                const prev = items[(idx - 1 + items.length) % items.length];
                if (prev && !prev.disabled) onChange(prev.id);
              }
            }}
            className={cn(
              'rounded-md px-2.5 py-1 text-xs font-semibold transition-colors',
              active
                ? 'bg-surface text-text-primary shadow-xs'
                : 'text-text-secondary hover:text-text-primary',
            )}
          >
            {item.label}
          </button>
        );
      })}
    </div>
  );
}
