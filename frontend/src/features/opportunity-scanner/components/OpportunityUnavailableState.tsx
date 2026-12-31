import { EmptyState } from '../../../components/shared';
import { Button, Card } from '../../../components/ui';

export interface OpportunityUnavailableStateProps {
  readonly reason: string;
  readonly onRetry: () => void;
}

export function OpportunityUnavailableState({
  reason,
  onRetry,
}: OpportunityUnavailableStateProps) {
  return (
    <Card subtle>
      <EmptyState
        title="Opportunity scanner data unavailable"
        description={reason}
        action={
          <Button variant="primary" size="sm" onClick={onRetry}>
            Retry
          </Button>
        }
      />
    </Card>
  );
}
