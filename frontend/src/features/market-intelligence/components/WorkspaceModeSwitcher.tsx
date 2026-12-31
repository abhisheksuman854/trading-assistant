import { StatusIndicator } from '../../../components/shared';
import { Card } from '../../../components/ui';
import type { WorkspaceMode } from '../../../stores/useWorkspaceStore';
import { cn } from '../../../utils/cn';
import type { WorkspaceResolution } from '../types/marketIntelligence';

export interface WorkspaceModeSwitcherProps {
  readonly workspaceMode: WorkspaceMode;
  readonly resolution: WorkspaceResolution;
  readonly onSelectMode: (mode: WorkspaceMode) => void;
}

const MODE_OPTIONS: readonly { readonly id: WorkspaceMode; readonly label: string }[] = [
  { id: 'AUTO', label: 'Auto' },
  { id: 'LIVE_MARKET', label: 'Live Market' },
  { id: 'HISTORICAL_EOD', label: 'Historical EOD' },
];

function activeSourceBadge(source: WorkspaceResolution['activeSource']) {
  if (source === 'LIVE_MARKET') {
    return { label: 'LIVE MARKET ACTIVE', variant: 'success' as const };
  }
  if (source === 'HISTORICAL_EOD') {
    return { label: 'USING HISTORICAL EOD', variant: 'info' as const };
  }
  return { label: 'UNAVAILABLE', variant: 'warning' as const };
}

export function WorkspaceModeSwitcher({
  workspaceMode,
  resolution,
  onSelectMode,
}: WorkspaceModeSwitcherProps) {
  const badge = activeSourceBadge(resolution.activeSource);

  return (
    <Card subtle className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-bold text-text-primary">Workspace Mode</span>
            <StatusIndicator label={badge.label} variant={badge.variant} />
          </div>
          <p className="text-[11px] text-text-secondary">
            Display preference only — switching modes never authenticates a broker, changes broker selection, or subscribes symbols.
          </p>
        </div>

        <div
          role="group"
          aria-label="Workspace Mode Switcher"
          className="inline-flex items-center rounded-lg border border-border-strong bg-surface p-0.5"
        >
          {MODE_OPTIONS.map((opt) => {
            const active = workspaceMode === opt.id;
            return (
              <button
                key={opt.id}
                type="button"
                aria-pressed={active}
                onClick={() => onSelectMode(opt.id)}
                className={cn(
                  'rounded-md px-3 py-1 text-xs font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-info',
                  active
                    ? 'bg-brand text-white'
                    : 'text-text-secondary hover:text-text-primary',
                )}
              >
                {opt.label}
              </button>
            );
          })}
        </div>
      </div>

      <p className="font-mono text-[11px] text-text-primary" role="status">
        {resolution.reason}
      </p>
    </Card>
  );
}
