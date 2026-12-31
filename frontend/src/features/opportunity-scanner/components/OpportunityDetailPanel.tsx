import { Button, Card } from '../../../components/ui';
import { DataFreshnessIndicator } from '../../brokers/components';
import { extractDecision, extractProgressionState, extractRanking } from '../hooks/useOpportunities';
import type { OpportunityAssessmentRow } from '../types/opportunity';
import { OpportunityDecisionBadge } from './OpportunityDecisionBadge';
import { OpportunityProgressionIndicator } from './OpportunityProgressionIndicator';
import { OpportunityRiskPanel } from './OpportunityRiskPanel';
import { OpportunityScoreDisplay } from './OpportunityScoreDisplay';

export interface OpportunityDetailPanelProps {
  readonly item: OpportunityAssessmentRow;
  readonly onClose: () => void;
}

export function OpportunityDetailPanel({ item, onClose }: OpportunityDetailPanelProps) {
  const decision = extractDecision(item);
  const progression = extractProgressionState(item);
  const ranking = extractRanking(item);
  const supporting = item.supporting_evidence ?? [];
  const missing = item.missing_evidence ?? [];
  const strengthening = item.strengthening_conditions ?? [];
  const px = item.structural_levels?.last_eod_close;

  return (
    <Card className="space-y-4 border-brand/40" aria-label={`Opportunity details for ${item.symbol}`}>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="font-mono text-base font-bold text-text-primary">{item.symbol}</h3>
            <OpportunityDecisionBadge decision={decision} />
            <DataFreshnessIndicator freshness={item.data_freshness ?? 'UNAVAILABLE'} />
          </div>
          <p className="font-mono text-[11px] text-text-secondary">
            Price: {typeof px === 'number' ? `₹${px.toFixed(2)}` : 'Unavailable'} · Session:{' '}
            {item.session_date ?? 'Unavailable'} · Source: {item.data_source ?? 'PUBLIC_NSE_EOD'}
          </p>
        </div>

        <Button variant="ghost" size="sm" onClick={onClose}>
          Close Details
        </Button>
      </div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <Card subtle className="space-y-2">
          <h4 className="text-xs font-bold text-text-primary">Decision &amp; Ranking</h4>
          <OpportunityDecisionBadge decision={decision} showDescription />
          <OpportunityScoreDisplay
            score={ranking.score}
            rank={ranking.rank}
            priorityGroup={ranking.priorityGroup}
            components={ranking.components}
            showBreakdown
          />
          {ranking.explanation && (
            <p className="text-xs text-text-secondary">{ranking.explanation}</p>
          )}
        </Card>

        <Card subtle className="space-y-2">
          <h4 className="text-xs font-bold text-text-primary">Setup Lifecycle &amp; Progression</h4>
          <OpportunityProgressionIndicator
            lifecycleState={item.lifecycle_state}
            progressionState={progression}
            showExplanation
          />
          {typeof item.setup_progression === 'object' &&
            (item.setup_progression?.explanation ?? item.setup_progression?.summary) && (
              <p className="text-xs text-text-secondary">
                {item.setup_progression.explanation ?? item.setup_progression.summary}
              </p>
            )}
        </Card>
      </div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <Card subtle className="space-y-2">
          <h4 className="text-xs font-bold text-text-primary">Why This Opportunity Appeared</h4>
          {item.explanation && <p className="text-xs text-text-primary">{item.explanation}</p>}
          {item.breakout_status && (
            <p className="font-mono text-[11px] text-text-secondary">
              Breakout status: {item.breakout_status}
            </p>
          )}
          {supporting.length > 0 ? (
            <ul className="list-disc space-y-0.5 pl-4 text-xs text-text-secondary">
              {supporting.map((ev, i) => (
                <li key={i}>{ev}</li>
              ))}
            </ul>
          ) : (
            <p className="text-xs text-text-secondary">No additional supporting evidence listed.</p>
          )}
        </Card>

        <Card subtle className="space-y-2">
          <h4 className="text-xs font-bold text-text-primary">What Is Missing</h4>
          {missing.length > 0 ? (
            <ul className="list-disc space-y-0.5 pl-4 text-xs text-text-secondary">
              {missing.map((m, i) => (
                <li key={i}>{m}</li>
              ))}
            </ul>
          ) : (
            <p className="text-xs text-text-secondary">No missing evidence items reported.</p>
          )}
          {strengthening.length > 0 && (
            <div className="space-y-0.5 pt-1 text-xs text-text-secondary">
              <div className="font-semibold text-text-primary">Conditions to strengthen:</div>
              <ul className="list-disc space-y-0.5 pl-4">
                {strengthening.map((st, i) => (
                  <li key={i}>{st}</li>
                ))}
              </ul>
            </div>
          )}
        </Card>
      </div>

      <OpportunityRiskPanel item={item} />
    </Card>
  );
}
