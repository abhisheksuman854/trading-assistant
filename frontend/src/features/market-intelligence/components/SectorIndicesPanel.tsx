import { EmptyState } from '../../../components/shared';
import { Card } from '../../../components/ui';
import type { MarketIndexQuote } from '../../../types';
import { DataFreshnessIndicator } from '../../brokers/components';
import { cn } from '../../../utils/cn';

export interface SectorIndicesPanelProps {
  readonly indices: readonly MarketIndexQuote[] | null | undefined;
}

const EXPECTED_SECTORS = [
  { key: 'NIFTY IT', label: 'Nifty IT' },
  { key: 'NIFTY PHARMA', label: 'Nifty Pharma' },
  { key: 'NIFTY FMCG', label: 'Nifty FMCG' },
  { key: 'NIFTY AUTO', label: 'Nifty Auto' },
  { key: 'NIFTY METAL', label: 'Nifty Metal' },
] as const;

function findSector(indices: readonly MarketIndexQuote[] | null | undefined, key: string): MarketIndexQuote | undefined {
  if (!indices) return undefined;
  return indices.find((item) => {
    const sym = String(item.symbol ?? '').toUpperCase();
    const name = String(item.name ?? item.index_name ?? '').toUpperCase();
    return sym === key || name === key;
  });
}

function fmtNum(val: number | null | undefined): string {
  return typeof val === 'number' && Number.isFinite(val)
    ? val.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
    : 'UNAVAILABLE';
}

export function SectorIndicesPanel({ indices }: SectorIndicesPanelProps) {
  const hasAny = Array.isArray(indices) && indices.length > 0;

  return (
    <Card subtle className="space-y-2 p-3" aria-label="Sector Indices">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="space-y-0.5">
          <h3 className="text-sm font-bold text-text-primary">Sector Indices</h3>
          <p className="text-[11px] text-text-secondary">
            Historical EOD sector index moves (PUBLIC_NSE_EOD). Index-level only — no constituent advance/decline counts.
          </p>
        </div>
        <DataFreshnessIndicator freshness={hasAny ? 'HISTORICAL_EOD' : 'UNAVAILABLE'} />
      </div>

      {!hasAny ? (
        <EmptyState
          title="Sector indices unavailable"
          description="No verified sector index EOD snapshots were returned."
        />
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[360px] border-collapse text-left font-mono text-xs tabular-nums">
            <thead>
              <tr className="border-b border-border text-[10px] uppercase tracking-wide text-text-secondary">
                <th className="py-1.5 pr-3">Index</th>
                <th className="py-1.5 pr-3 text-right">Close</th>
                <th className="py-1.5 pr-3 text-right">Change</th>
                <th className="py-1.5 pr-3 text-right">% Change</th>
                <th className="py-1.5">Session</th>
              </tr>
            </thead>
            <tbody>
              {EXPECTED_SECTORS.map((sec) => {
                const q = findSector(indices, sec.key);
                const val = q?.value ?? q?.close;
                const hasVal = typeof val === 'number' && Number.isFinite(val);
                const chgPts = q?.change_pts;
                const chgPct = q?.change_pct;
                const hasChg =
                  typeof chgPts === 'number' &&
                  Number.isFinite(chgPts) &&
                  typeof chgPct === 'number' &&
                  Number.isFinite(chgPct);
                const isPos = hasChg && chgPts >= 0;

                return (
                  <tr key={sec.key} className="border-b border-border/50 last:border-b-0">
                    <td className="py-1.5 pr-3 font-bold text-text-primary">{sec.label}</td>
                    <td className="py-1.5 pr-3 text-right text-text-primary">
                      {hasVal ? fmtNum(val) : 'UNAVAILABLE'}
                    </td>
                    <td
                      className={cn(
                        'py-1.5 pr-3 text-right',
                        !hasChg ? 'text-text-secondary' : isPos ? 'text-success' : 'text-danger',
                      )}
                    >
                      {hasChg ? `${chgPts >= 0 ? '+' : ''}${chgPts.toFixed(2)}` : 'UNAVAILABLE'}
                    </td>
                    <td
                      className={cn(
                        'py-1.5 pr-3 text-right font-semibold',
                        !hasChg ? 'text-text-secondary' : isPos ? 'text-success' : 'text-danger',
                      )}
                    >
                      {hasChg ? `${chgPct >= 0 ? '+' : ''}${chgPct.toFixed(2)}%` : 'UNAVAILABLE'}
                    </td>
                    <td className="py-1.5 text-text-secondary">
                      {q?.session_date ?? 'UNAVAILABLE'}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
