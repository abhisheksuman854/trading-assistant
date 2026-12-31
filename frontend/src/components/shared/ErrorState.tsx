import { Button, Card } from '../ui';

export interface ErrorStateProps {
  readonly message: string;
  readonly title?: string;
  readonly onRetry?: () => void;
}

export function ErrorState({ title = 'Unable to load data', message, onRetry }: ErrorStateProps) {
  return (
    <Card role="alert" className="border-danger/35 bg-danger/10 space-y-2">
      <p className="text-xs font-bold text-danger">{title}</p>
      <p className="text-xs text-text-primary">{message}</p>
      {onRetry && (
        <div>
          <Button variant="secondary" size="sm" onClick={onRetry}>
            Retry
          </Button>
        </div>
      )}
    </Card>
  );
}
