import { EmptyState } from '../../../components/shared';
import { Button } from '../../../components/ui';

export interface OpportunityEmptyStateProps {
  readonly title?: string;
  readonly description?: string;
  readonly onReset?: () => void;
}

export function OpportunityEmptyState({
  title = 'No opportunities match current filters',
  description = 'Try resetting filters or inspecting another lifecycle state. TradeLens never fabricates opportunities.',
  onReset,
}: OpportunityEmptyStateProps) {
  return (
    <EmptyState
      title={title}
      description={description}
      action={
        onReset ? (
          <Button variant="secondary" size="sm" onClick={onReset}>
            Reset Filters
          </Button>
        ) : undefined
      }
    />
  );
}
