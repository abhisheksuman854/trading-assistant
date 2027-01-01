import { useState } from 'react';
import { Card } from '../../../components/ui';
import { useAppStore } from '../../../stores/useAppStore';
import type { MarketIndexQuote } from '../../../types';
import { DataFreshnessIndicator } from '../../brokers/components';

const CANONICAL_INDICES = [
  { key: 'NIFTY 50', label: 'NIFTY 50', aliases: ['NIFTY 50', 'NIFTY50'] },
  { key: 'BANKNIFTY', label: 'BANK NIFTY', aliases: ['BANKNIFTY', 'NIFTY BANK'] },
  { key: 'FINNIFTY', label: 'FINNIFTY', aliases: ['FINNIFTY', 'NIFTY FINANCIAL SERVICES', 'NIFTY FIN SERVICE'] },
  { key: 'MIDCPNIFTY', label: 'MIDCPNIFTY', aliases: ['MIDCPNIFTY', 'NIFTY MIDCAP SELECT'] },
  { key: 'INDIA VIX', label: 'INDIA VIX', aliases: ['INDIA VIX', 'INDIAVIX'] },
] as const;

function findQuote(
  indices: readonly Record<string, unknown>[] | undefined,
  aliases: readonly string[],
): MarketIndexQuote | undefined {
  if (!indices) return undefined;
  return indices.find((raw) => {
    const q = raw as MarketIndexQuote;
    const sym = String(q.symbol ?? q.name ?? '').toUpperCase();
    return aliases.includes(sym);
  }) as MarketIndexQuote | undefined;
}

function fmtNum(val: number | null | undefined, digits = 2): string {
  return typeof val === 'number' && Number.isFinite(val)
    ? val.toLocaleString('en-IN', { maximumFractionDigits: digits })
    : 'UNAVAILABLE';
}

function fmtChg(quote: MarketIndexQuote | undefined): string {
  const pts = quote?.change_pts;
  const pct = quote?.change_pct;
  if (typeof pts !== 'number' || !Number.isFinite(pts) || typeof pct !== 'number' || !Number.isFinite(pct)) {
    return 'UNAVAILABLE';
  }
  const s = pts >= 0 ? '+' : '';
  return `${s}${pts.toFixed(2)} (${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%)`;
}

export function IndexDetailsOhlcPanel() {
  const scan = useAppStore((s) => s.scan);
  const [expanded, setExpanded] = useState(false);

  return (
    <Card subtle className="p-3" aria-label="Index Details and OHLC">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded((prev) => !prev)}
          className="flex items-center gap-2 text-left text-xs font-bold text-text-primary hover:text-brand focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-info"
        >
          <span aria-hidden="true">{expanded ? '▾' : '▸'}</span>
          <span>Index Details / OHLC (Canonical Header Source)</span>
        </button>
        <span className="font-mono text-[10px] text-text-secondary">
          {expanded ? 'Click to collapse' : 'Expand for Open / High / Low / Prev Close / Volume / Turnover'}
        </span>
      </div>

      {expanded && (
        <div className="mt-2.5 overflow-x-auto">
          <table className="w-full min-w-[780px] border-collapse text-left font-mono text-[11px] tabular-nums">
            <thead>
              <tr className="border-b border-border text-[10px] uppercase tracking-wide text-text-secondary">
                <th className="py-1.5 pr-3">Index</th>
                <th className="py-1.5 pr-3">Status</th>
                <th className="py-1.5 pr-3 text-right">Value</th>
                <th className="py-1.5 pr-3 text-right">Prev Close</th>
                <th className="py-1.5 pr-3 text-right">Change</th>
                <th className="py-1.5 pr-3 text-right">Open</th>
                <th className="py-1.5 pr-3 text-right">High</th>
                <th className="py-1.5 pr-3 text-right">Low</th>
                <th className="py-1.5 pr-3 text-right">Volume</th>
                <th className="py-1.5 pr-3 text-right">Turnover (Cr)</th>
                <th className="py-1.5 pr-3">Source</th>
                <th className="py-1.5">Session Date</th>
              </tr>
            </thead>
            <tbody>
              {CANONICAL_INDICES.map((cfg) => {
                const q = findQuote(scan?.indices, cfg.aliases);
                const val = q?.value ?? q?.ltp ?? q?.close;
                const freshness =
                  q?.is_live === true && String(q?.freshness_status ?? '').toUpperCase() === 'LIVE'
                    ? 'LIVE'
                    : q?.data_status === 'HISTORICAL_EOD'
                      ? 'HISTORICAL_EOD'
                      : q?.data_status === 'LAST_RECEIVED'
                        ? 'LAST_RECEIVED'
                        : 'UNAVAILABLE';
                return (
                  <tr key={cfg.key} className="border-b border-border/50 last:border-b-0">
                    <td className="py-1.5 pr-3 font-bold text-text-primary">{cfg.label}</td>
                    <td className="py-1.5 pr-3">
                      <DataFreshnessIndicator freshness={freshness} />
                    </td>
                    <td className="py-1.5 pr-3 text-right text-text-primary">{fmtNum(val)}</td>
                    <td className="py-1.5 pr-3 text-right text-text-secondary">{fmtNum(q?.previous_close)}</td>
                    <td className="py-1.5 pr-3 text-right text-text-secondary">{fmtChg(q)}</td>
                    <td className="py-1.5 pr-3 text-right text-text-secondary">{fmtNum(q?.open)}</td>
                    <td className="py-1.5 pr-3 text-right text-text-secondary">{fmtNum(q?.high)}</td>
                    <td className="py-1.5 pr-3 text-right text-text-secondary">{fmtNum(q?.low)}</td>
                    <td className="py-1.5 pr-3 text-right text-text-secondary">
                      {typeof q?.volume === 'number' && Number.isFinite(q.volume)
                        ? q.volume.toLocaleString('en-IN')
                        : 'UNAVAILABLE'}
                    </td>
                    <td className="py-1.5 pr-3 text-right text-text-secondary">{fmtNum(q?.turnover_cr)}</td>
                    <td className="py-1.5 pr-3 text-text-secondary">{q?.data_source ?? q?.source ?? 'UNAVAILABLE'}</td>
                    <td className="py-1.5 text-text-secondary">{q?.session_date ?? 'UNAVAILABLE'}</td>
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
