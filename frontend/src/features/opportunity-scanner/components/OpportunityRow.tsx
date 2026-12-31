import { Badge, Button } from '../../../components/ui';
import { DataFreshnessIndicator } from '../../brokers/components';
import { extractDecision, extractProgressionState, extractRanking } from '../hooks/useOpportunities';
import type { OpportunityAssessmentRow } from '../types/opportunity';
import { OpportunityDecisionBadge } from './OpportunityDecisionBadge';
import { OpportunityProgressionIndicator } from './OpportunityProgressionIndicator';
import { OpportunityScoreDisplay } from './OpportunityScoreDisplay';

export interface OpportunityRowProps {
  readonly item: OpportunityAssessmentRow;
  readonly selected: boolean;
  readonly onSelect: (symbol: string) => void;
}

function formatPrice(item: OpportunityAssessmentRow): string {
  const px = item.structural_levels?.last_eod_close;
  return typeof px === 'number' && Number.isFinite(px) ? `₹${px.toFixed(2)}` : 'Unavailable';
}

export function OpportunityRow({ item, selected, onSelect }: OpportunityRowProps) {
  const decision = extractDecision(item);
  const progression = extractProgressionState(item);
  const ranking = extractRanking(item);
  const reasonText =
    item.explanation ??
    item.missing_evidence?.[0] ??
    item.warning_conditions?.[0] ??
    '--';

  return (
    <tr
      className={`border-t border-border transition-colors hover:bg-surface-hover/50 ${
        selected ? 'bg-brand/10' : ''
      }`}
    >
      <td className="py-2 pr-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="font-mono text-xs font-bold text-text-primary">{item.symbol}</span>
          <Badge variant="neutral">{item.exchange ?? 'NSE'}</Badge>
        </div>
        {item.company_name && (
          <div className="text-[11px] text-text-secondary">{item.company_name}</div>
        )}
      </td>
      <td className="py-2 pr-2 font-mono text-xs text-text-primary">
        <div>{formatPrice(item)}</div>
        <div className="text-[10px] text-text-secondary">{item.session_date ?? '--'}</div>
      </td>
      <td className="py-2 pr-2">
        <DataFreshnessIndicator freshness={item.data_freshness ?? 'UNAVAILABLE'} />
        <div className="mt-0.5 font-mono text-[10px] text-text-secondary">
          {item.data_source ?? 'PUBLIC_NSE_EOD'}
        </div>
      </td>
      <td className="py-2 pr-2">
        <OpportunityDecisionBadge decision={decision} />
      </td>
      <td className="py-2 pr-2">
        <OpportunityScoreDisplay
          score={ranking.score}
          rank={ranking.rank}
          priorityGroup={ranking.priorityGroup}
        />
      </td>
      <td className="py-2 pr-2">
        <OpportunityProgressionIndicator
          lifecycleState={item.lifecycle_state}
          progressionState={progression}
        />
      </td>
      <td className="max-w-xs py-2 pr-2 text-[11px] text-text-secondary">
        <div className="line-clamp-2">{reasonText}</div>
      </td>
      <td className="py-2 pl-2 text-right">
        <Button
          variant={selected ? 'primary' : 'secondary'}
          size="sm"
          onClick={() => onSelect(item.symbol)}
        >
          {selected ? 'Selected' : 'Inspect'}
        </Button>
      </td>
    </tr>
  );
}
