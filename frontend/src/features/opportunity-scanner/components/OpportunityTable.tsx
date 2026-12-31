import { Badge, Button, Card, Table } from '../../../components/ui';
import { DataFreshnessIndicator } from '../../brokers/components';
import { extractDecision, extractProgressionState, extractRanking } from '../hooks/useOpportunities';
import type { OpportunityAssessmentRow } from '../types/opportunity';
import { OpportunityDecisionBadge } from './OpportunityDecisionBadge';
import { OpportunityEmptyState } from './OpportunityEmptyState';
import { OpportunityProgressionIndicator } from './OpportunityProgressionIndicator';
import { OpportunityRow } from './OpportunityRow';
import { OpportunityScoreDisplay } from './OpportunityScoreDisplay';

export interface OpportunityTableProps {
  readonly rows: readonly OpportunityAssessmentRow[];
  readonly selectedSymbol: string | null;
  readonly onSelectSymbol: (symbol: string) => void;
  readonly onResetFilters: () => void;
}

export function OpportunityTable({
  rows,
  selectedSymbol,
  onSelectSymbol,
  onResetFilters,
}: OpportunityTableProps) {
  if (rows.length === 0) {
    return <OpportunityEmptyState onReset={onResetFilters} />;
  }

  return (
    <div className="space-y-3">
      {/* Desktop table */}
      <div className="hidden md:block">
        <Table>
          <thead className="text-[10px] uppercase text-text-secondary">
            <tr>
              <th className="py-1.5 pr-2">Symbol</th>
              <th className="py-1.5 pr-2">Price / Session</th>
              <th className="py-1.5 pr-2">Provenance</th>
              <th className="py-1.5 pr-2">Decision</th>
              <th className="py-1.5 pr-2">Rank / Score</th>
              <th className="py-1.5 pr-2">Lifecycle &amp; Progression</th>
              <th className="py-1.5 pr-2">Reason</th>
              <th className="py-1.5 pl-2 text-right">Details</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((item) => (
              <OpportunityRow
                key={`${item.exchange ?? 'NSE'}:${item.symbol}`}
                item={item}
                selected={item.symbol === selectedSymbol}
                onSelect={onSelectSymbol}
              />
            ))}
          </tbody>
        </Table>
      </div>

      {/* Narrow-screen responsive cards */}
      <div className="grid grid-cols-1 gap-2 md:hidden">
        {rows.map((item) => {
          const decision = extractDecision(item);
          const progression = extractProgressionState(item);
          const ranking = extractRanking(item);
          const px = item.structural_levels?.last_eod_close;
          return (
            <Card key={`${item.exchange ?? 'NSE'}:${item.symbol}`} subtle className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5">
                  <span className="font-mono text-xs font-bold text-text-primary">{item.symbol}</span>
                  <Badge variant="neutral">{item.exchange ?? 'NSE'}</Badge>
                </div>
                <OpportunityDecisionBadge decision={decision} />
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="font-mono text-text-primary">
                  {typeof px === 'number' ? `₹${px.toFixed(2)}` : 'Unavailable'} ({item.session_date ?? '--'})
                </span>
                <DataFreshnessIndicator freshness={item.data_freshness ?? 'UNAVAILABLE'} />
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2">
                <OpportunityProgressionIndicator
                  lifecycleState={item.lifecycle_state}
                  progressionState={progression}
                />
                <OpportunityScoreDisplay score={ranking.score} rank={ranking.rank} />
              </div>

              <Button
                variant={item.symbol === selectedSymbol ? 'primary' : 'secondary'}
                size="sm"
                onClick={() => onSelectSymbol(item.symbol)}
              >
                {item.symbol === selectedSymbol ? 'Selected' : 'Inspect'}
              </Button>
            </Card>
          );
        })}
      </div>
    </div>
  );
}
