import { Card, Skeleton, Spinner } from '../ui';

export interface LoadingStateProps {
  readonly label?: string;
  readonly rows?: number;
}

export function LoadingState({ label = 'Loading...', rows = 3 }: LoadingStateProps) {
  return (
    <Card subtle className="space-y-2.5" aria-busy="true">
      <div className="flex items-center gap-2 text-xs text-text-secondary">
        <Spinner size="sm" label={label} />
        <span>{label}</span>
      </div>
      <div className="space-y-1.5">
        {Array.from({ length: rows }).map((_, idx) => (
          <Skeleton key={idx} className="h-4 w-full" />
        ))}
      </div>
    </Card>
  );
}
