import { Input, type InputProps } from '../ui';

export interface SearchInputProps extends Omit<InputProps, 'type'> {
  readonly onClear?: () => void;
}

export function SearchInput({ value, onClear, placeholder = 'Search...', ...rest }: SearchInputProps) {
  const hasValue = typeof value === 'string' && value.length > 0;
  return (
    <div className="relative inline-flex items-center">
      <Input type="search" value={value} placeholder={placeholder} {...rest} />
      {hasValue && onClear && (
        <button
          type="button"
          onClick={onClear}
          aria-label="Clear search"
          className="absolute right-2 text-[11px] text-text-muted hover:text-text-primary"
        >
          Clear
        </button>
      )}
    </div>
  );
}
