import { EmptyState } from '../../../components/shared';
import { Card } from '../../../components/ui';
import type { MarketMoverItem, MarketMoversPayload } from '../../../types';
import { DataFreshnessIndicator } from '../../brokers/components';
import { cn } from '../../../utils/cn';

export interface TopMoversPanelProps {
  readonly movers: MarketMoversPayload | null | undefined;
}

function formatTurnover(inr: number): string {
  if (!Number.isFinite(inr) || inr < 0) return '--';
  const cr = inr / 1e7;
  if (cr >= 1) return `₹${cr.toFixed(1)}Cr`;
  return `₹${(inr / 1e5).toFixed(0)}L`;
}

function MoverTable({
  title,
  items,
  tone,
}: {
  readonly title: string;
  readonly items: readonly MarketMoverItem[];
  readonly tone: 'gainer' | 'loser';
}) {
  return (
    <div className="space-y-1.5">
      <h4 className="text-xs font-bold text-text-primary">{title}</h4>
      {items.length === 0 ? (
        <p className="text-[11px] text-text-secondary">No qualifying EQ stocks for this list.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[260px] border-collapse text-left font-mono text-[11px] tabular-nums">
            <thead>
              <tr className="border-b border-border text-[10px] uppercase tracking-wide text-text-secondary">
                <th className="py-1 pr-2">Symbol</th>
                <th className="py-1 pr-2 text-right">% Chg</th>
                <th className="py-1 pr-2 text-right">Chg</th>
                <th className="py-1 text-right">Turnover</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={`${item.isin}-${item.symbol}`} className="border-b border-border/50 last:border-b-0">
                  <td className="py-1 pr-2 font-bold text-text-primary">{item.symbol}</td>
                  <td
                    className={cn(
                      'py-1 pr-2 text-right font-semibold',
                      tone === 'gainer' ? 'text-success' : 'text-danger',
                    )}
                  >
                    {item.change_pct >= 0 ? '+' : ''}
                    {item.change_pct.toFixed(2)}%
                  </td>
                  <td className="py-1 pr-2 text-right text-text-secondary">
                    {item.change_pts >= 0 ? '+' : ''}
                    {item.change_pts.toFixed(2)}
                  </td>
                  <td className="py-1 text-right text-text-secondary">{formatTurnover(item.turnover)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function TopMoversPanel({ movers }: TopMoversPanelProps) {
  const gainers = (movers?.top_gainers ?? []).slice(0, 5);
  const losers = (movers?.top_losers ?? []).slice(0, 5);
  const available = movers?.data_status === 'HISTORICAL_EOD' && (gainers.length > 0 || losers.length > 0);
  const thresholdLakh = movers?.liquidity_threshold ? Math.round(movers.liquidity_threshold / 1e5) : 25;

  return (
    <Card subtle className="space-y-2.5 p-3" aria-label="Top Gainers and Losers">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="space-y-0.5">
          <h3 className="text-sm font-bold text-text-primary">Top Gainers / Top Losers</h3>
          <p className="text-[11px] text-text-secondary">
            Liquidity filter: Minimum ₹{thresholdLakh} lakh turnover. Historical EOD moves only — not BUY/SELL signals.
          </p>
        </div>
        <DataFreshnessIndicator freshness={available ? 'HISTORICAL_EOD' : 'UNAVAILABLE'} />
      </div>

      {!available ? (
        <EmptyState
          title="Top movers unavailable"
          description="No verified EQ-series gainers or losers are available for this session."
        />
      ) : (
        <div className="grid grid-cols-1 gap-3">
          <MoverTable title="Top 5 Gainers" items={gainers} tone="gainer" />
          <MoverTable title="Top 5 Losers" items={losers} tone="loser" />
        </div>
      )}

      <p className="font-mono text-[10px] text-text-secondary">
        Source: {movers?.source ?? 'PUBLIC_NSE_EOD'} · Session: {movers?.session_date ?? '--'}
      </p>
    </Card>
  );
}
