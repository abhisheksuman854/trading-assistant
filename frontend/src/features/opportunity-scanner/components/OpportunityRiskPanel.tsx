import { Card } from '../../../components/ui';
import type { OpportunityAssessmentRow } from '../types/opportunity';

export interface OpportunityRiskPanelProps {
  readonly item: OpportunityAssessmentRow;
}

export function OpportunityRiskPanel({ item }: OpportunityRiskPanelProps) {
  const warnings = item.warning_conditions ?? [];
  const invalidations = item.invalidation_conditions ?? [];
  const hasAny =
    Boolean(item.failure_warning) ||
    Boolean(item.risk_classification) ||
    warnings.length > 0 ||
    invalidations.length > 0;

  return (
    <Card subtle className="space-y-2" aria-label="Risk and Failure Warnings">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-xs font-bold text-text-primary">What Could Go Wrong (Risk &amp; Failure Analysis)</h4>
        {item.risk_classification && (
          <span className="font-mono text-[11px] text-warning">{item.risk_classification}</span>
        )}
      </div>

      {!hasAny ? (
        <p className="text-xs text-text-secondary">
          Risk analysis is unavailable or no specific failure warnings were returned by the backend.
        </p>
      ) : (
        <div className="space-y-1.5 text-xs text-text-secondary">
          {item.failure_warning && (
            <p className="font-semibold text-warning">{item.failure_warning}</p>
          )}
          {warnings.length > 0 && (
            <ul className="list-disc space-y-0.5 pl-4">
              {warnings.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          )}
          {invalidations.length > 0 && (
            <div className="space-y-0.5">
              <div className="font-semibold text-danger">Invalidation conditions:</div>
              <ul className="list-disc space-y-0.5 pl-4">
                {invalidations.map((inv, i) => (
                  <li key={i}>{inv}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </Card>
  );
}
