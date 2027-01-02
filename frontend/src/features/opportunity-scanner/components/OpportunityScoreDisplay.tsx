import { Badge } from '../../../components/ui';

export interface OpportunityScoreDisplayProps {
  readonly score: number | null | undefined;
  readonly rank?: number | null;
  readonly priorityGroup?: string | null;
  readonly components?: Record<string, number | null>;
  readonly showBreakdown?: boolean;
}

export function OpportunityScoreDisplay({
  score,
  rank,
  priorityGroup,
  components,
  showBreakdown = false,
}: OpportunityScoreDisplayProps) {
  const hasScore = typeof score === 'number' && Number.isFinite(score);

  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-center gap-1.5">
        <span
          className="font-mono text-xs font-bold text-text-primary"
          title="Relative priority score (0–100) including decision eligibility — not a win probability"
        >
          {hasScore ? `Priority: ${score.toFixed(1)}` : 'Priority: Unavailable'}
        </span>
        {typeof rank === 'number' && (
          <Badge variant="neutral">#{rank}</Badge>
        )}
        {priorityGroup && <Badge variant="info">{priorityGroup}</Badge>}
      </div>

      {showBreakdown && (
        <div className="space-y-1">
          <p className="text-[11px] text-text-secondary">
            Ranking indicator only — not a win probability, expected return, or trade order.
          </p>
          {components && Object.keys(components).length > 0 && (
            <div className="flex flex-wrap gap-1.5 font-mono text-[10px] text-text-secondary">
              {Object.entries(components).map(([key, val]) => (
                <span key={key} className="rounded border border-border px-1.5 py-0.5">
                  {key}: {typeof val === 'number' ? val.toFixed(2) : 'Unavailable'}
                </span>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
