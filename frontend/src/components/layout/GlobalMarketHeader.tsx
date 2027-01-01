import { useEffect } from 'react';
import { formatTimestamp } from '../../features/brokers/utils/brokerPresentation';
import { useAppStore } from '../../stores/useAppStore';
import { useWorkspaceStore } from '../../stores/useWorkspaceStore';
import type { MarketIndexQuote } from '../../types';
import { cn } from '../../utils/cn';

const TERMINAL_INDICES = [
  { key: 'NIFTY 50', label: 'NIFTY 50', aliases: ['NIFTY 50', 'NIFTY50'] },
  { key: 'BANKNIFTY', label: 'BANK NIFTY', aliases: ['BANKNIFTY', 'NIFTY BANK'] },
  { key: 'FINNIFTY', label: 'FINNIFTY', aliases: ['FINNIFTY', 'NIFTY FIN SERVICE'] },
  { key: 'MIDCPNIFTY', label: 'MIDCPNIFTY', aliases: ['MIDCPNIFTY', 'NIFTY MIDCAP SELECT'] },
  { key: 'INDIA VIX', label: 'INDIA VIX', aliases: ['INDIA VIX', 'INDIAVIX'] },
] as const;

type TickerStatus = 'LIVE' | 'LAST SNAPSHOT' | 'HISTORICAL EOD' | 'UNAVAILABLE';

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

function classifyStatus(quote: MarketIndexQuote | undefined): TickerStatus {
  if (!quote) return 'UNAVAILABLE';
  const val = quote.value ?? quote.ltp ?? quote.close;
  if (typeof val !== 'number' || !Number.isFinite(val)) return 'UNAVAILABLE';
  if (quote.is_live === true && String(quote.freshness_status ?? '').toUpperCase() === 'LIVE') {
    return 'LIVE';
  }
  const ds = String(quote.data_status ?? '').toUpperCase();
  const pc = String(quote.price_classification ?? '').toUpperCase();
  if (ds === 'HISTORICAL_EOD' || pc === 'HISTORICAL_EOD') {
    return 'HISTORICAL EOD';
  }
  if (ds === 'LAST_RECEIVED' || pc === 'LAST_KNOWN_SNAPSHOT' || quote.is_live === false) {
    return 'LAST SNAPSHOT';
  }
  return 'UNAVAILABLE';
}

function statusPillClass(status: TickerStatus): string {
  switch (status) {
    case 'LIVE':
      return 'bg-success/15 text-success border-success/35';
    case 'HISTORICAL EOD':
      return 'bg-info/15 text-info border-info/35';
    case 'LAST SNAPSHOT':
      return 'bg-warning/15 text-warning border-warning/35';
    default:
      return 'bg-surface-subtle text-text-secondary border-border-strong';
  }
}

function getQuoteTimestamp(quote: MarketIndexQuote | undefined): string {
  if (!quote) return 'Unavailable';
  const raw =
    quote.exchange_timestamp_utc ??
    quote.source_timestamp ??
    quote.received_at_utc ??
    quote.receipt_timestamp ??
    quote.last_updated_at ??
    quote.timestamp;
  return raw ? formatTimestamp(raw) : 'Unavailable';
}

export function GlobalMarketHeader() {
  const scan = useAppStore((s) => s.scan);
  const scanStatus = useAppStore((s) => s.scanStatus);
  const fetchScan = useAppStore((s) => s.fetchScan);
  const setActiveTab = useWorkspaceStore((s) => s.setActiveTab);

  useEffect(() => {
    // Fetch once on shared shell mount; never re-fetch on route navigation.
    if (scanStatus === 'idle' && !scan) {
      const controller = new AbortController();
      void fetchScan(controller.signal);
      return () => controller.abort();
    }
    return undefined;
  }, [scan, scanStatus, fetchScan]);

  return (
    <div
      aria-label="Global Market Header"
      className="border-b border-border bg-surface/95 backdrop-blur"
    >
      <div className="mx-auto max-w-[1440px] px-4 py-1.5">
        <div className="flex gap-2 overflow-x-auto pb-0.5 lg:grid lg:grid-cols-5 lg:overflow-visible lg:pb-0">
          {TERMINAL_INDICES.map((cfg) => {
            const quote = findQuote(scan?.indices, cfg.aliases);
            const val = quote?.value ?? quote?.ltp ?? quote?.close;
            const hasVal = typeof val === 'number' && Number.isFinite(val);
            const status = classifyStatus(quote);
            const absChg = quote?.change_pts;
            const pctChg = quote?.change_pct;
            const hasChg =
              typeof absChg === 'number' &&
              Number.isFinite(absChg) &&
              typeof pctChg === 'number' &&
              Number.isFinite(pctChg);
            const isPos = hasChg && absChg >= 0;
            const src = quote?.data_source ?? quote?.source ?? 'UNAVAILABLE';
            const ts = getQuoteTimestamp(quote);

            return (
              <button
                key={cfg.key}
                type="button"
                onClick={() => setActiveTab('intelligence')}
                title={`${cfg.label} · ${status} · Source: ${src} · Updated: ${ts}`}
                className="min-w-[185px] shrink-0 rounded-md border border-border bg-surface-subtle/70 px-2.5 py-1.5 text-left transition-colors hover:border-border-strong hover:bg-surface-hover focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-info lg:min-w-0"
              >
                <div className="flex items-center justify-between gap-1.5">
                  <span className="truncate font-mono text-[10px] font-bold tracking-wide text-text-secondary">
                    {cfg.label}
                  </span>
                  <span
                    className={cn(
                      'shrink-0 rounded border px-1 py-px font-mono text-[9px] font-semibold leading-none',
                      statusPillClass(status),
                    )}
                  >
                    {status}
                  </span>
                </div>

                <div className="mt-0.5 flex items-baseline justify-between gap-2 font-mono tabular-nums">
                  <span className="text-xs font-bold text-text-primary">
                    {hasVal ? val.toLocaleString('en-IN') : 'UNAVAILABLE'}
                  </span>
                  <span
                    className={cn(
                      'truncate text-[10px] font-semibold',
                      !hasChg
                        ? 'text-text-secondary'
                        : isPos
                          ? 'text-success'
                          : 'text-danger',
                    )}
                  >
                    {hasChg
                      ? `${absChg >= 0 ? '+' : ''}${absChg.toFixed(2)} (${pctChg >= 0 ? '+' : ''}${pctChg.toFixed(2)}%)`
                      : 'Chg: --'}
                  </span>
                </div>

                <div className="mt-0.5 truncate font-mono text-[9px] text-text-secondary">
                  {status === 'UNAVAILABLE' ? 'Source: UNAVAILABLE' : `${src} · ${ts}`}
                </div>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
