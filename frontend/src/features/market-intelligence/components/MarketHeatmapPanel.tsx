import { EmptyState } from '../../../components/shared';
import { Card } from '../../../components/ui';
import type { MarketMoversPayload } from '../../../types';
import { DataFreshnessIndicator } from '../../brokers/components';
import { cn } from '../../../utils/cn';

export interface MarketHeatmapPanelProps {
  readonly movers: MarketMoversPayload | null | undefined;
}

function formatTurnover(inr: number): string {
  if (!Number.isFinite(inr) || inr < 0) return '--';
  const cr = inr / 1e7;
  if (cr >= 1) return `₹${cr.toFixed(1)}Cr`;
  return `₹${(inr / 1e5).toFixed(0)}L`;
}

function tileTone(pct: number): string {
  if (pct >= 3) return 'bg-success/35 border-success/60 text-text-primary';
  if (pct > 0) return 'bg-success/15 border-success/35 text-text-primary';
  if (pct <= -3) return 'bg-danger/35 border-danger/60 text-text-primary';
  if (pct < 0) return 'bg-danger/15 border-danger/35 text-text-primary';
  return 'bg-surface-subtle border-border-strong text-text-secondary';
}

export function MarketHeatmapPanel({ movers }: MarketHeatmapPanelProps) {
  const tiles = (movers?.heatmap_tiles ?? []).slice(0, 24);
  const available = movers?.data_status === 'HISTORICAL_EOD' && tiles.length > 0;

  return (
    <Card subtle className="space-y-2.5 p-3" aria-label="Market Heatmap">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="space-y-0.5">
          <h3 className="text-sm font-bold text-text-primary">Market Heatmap</h3>
          <p className="font-mono text-[10px] font-semibold uppercase tracking-wide text-text-secondary">
            TOP 24 BY TURNOVER · HISTORICAL EOD
          </p>
        </div>
        <DataFreshnessIndicator freshness={available ? 'HISTORICAL_EOD' : 'UNAVAILABLE'} />
      </div>

      {!available ? (
        <EmptyState
          title="Heatmap unavailable"
          description="No verified liquid EQ-series session data is available for heatmap tiles."
        />
      ) : (
        <>
          <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4 md:grid-cols-6">
            {tiles.map((t) => (
              <div
                key={`${t.isin}-${t.symbol}`}
                title={`${t.symbol} · Close ₹${t.close} · ${t.change_pct >= 0 ? '+' : ''}${t.change_pct.toFixed(2)}% · Turnover ${formatTurnover(t.turnover)} · ${t.session_date}`}
                className={cn(
                  'rounded-md border px-2 py-2 text-center font-mono transition-colors',
                  tileTone(t.change_pct),
                )}
              >
                <div className="truncate text-[11px] font-bold">{t.symbol}</div>
                <div className="text-[11px] font-semibold tabular-nums">
                  {t.change_pct >= 0 ? '+' : ''}
                  {t.change_pct.toFixed(2)}%
                </div>
                <div className="text-[9px] text-text-secondary tabular-nums">
                  {formatTurnover(t.turnover)}
                </div>
              </div>
            ))}
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-text-secondary">
            <div className="flex flex-wrap items-center gap-2 font-mono">
              <span className="inline-flex items-center gap-1">
                <span className="inline-block h-2.5 w-2.5 rounded-sm bg-danger/35 border border-danger/60" />
                ≤ -3%
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="inline-block h-2.5 w-2.5 rounded-sm bg-danger/15 border border-danger/35" />
                &lt; 0%
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="inline-block h-2.5 w-2.5 rounded-sm bg-surface-subtle border border-border-strong" />
                0%
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="inline-block h-2.5 w-2.5 rounded-sm bg-success/15 border border-success/35" />
                &gt; 0%
              </span>
              <span className="inline-flex items-center gap-1">
                <span className="inline-block h-2.5 w-2.5 rounded-sm bg-success/35 border border-success/60" />
                ≥ +3%
              </span>
            </div>
            <span className="font-mono">
              Ordered by turnover (not market-cap or sector grouped) · Session: {movers?.session_date ?? '--'}
            </span>
          </div>
        </>
      )}
    </Card>
  );
}
