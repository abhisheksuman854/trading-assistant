/**
 * TradeLens AI — Presentation Mode & Plain-English Research Glossary (Lesson 11.6.27).
 * Strictly presentation-only: never modifies backend data, scoring, or auth state.
 */

export const UX_MODE_STORAGE_KEY = 'tradelens_ux_mode';
export const UX_MODE_BEGINNER = 'beginner';
export const UX_MODE_ADVANCED = 'advanced';

export const PLAIN_ENGLISH_GLOSSARY = [
  {
    term: '20-DMA',
    label: 'Average price over the last 20 trading sessions',
    explanation: 'Compares a stock or index close against its average closing price across the past 20 market days.',
    whereUsed: 'Market Intelligence · Chart Study',
  },
  {
    term: 'Advances / Declines',
    label: 'Number of stocks rising versus falling',
    explanation: 'Counts how many eligible NSE stocks finished higher than the previous session compared with how many finished lower.',
    whereUsed: 'Market Intelligence · Market Summary',
  },
  {
    term: 'Market Breadth',
    label: 'How widely stocks are participating in the market move',
    explanation: 'Strong index gains backed by many rising stocks show broader participation than gains led by only a few stocks.',
    whereUsed: 'Market Intelligence · Market Summary',
  },
  {
    term: 'NORMALIZED_CM_EOD_UNAVAILABLE',
    label: 'Verified stock-market data is unavailable',
    explanation: 'TradeLens could not find the verified daily NSE equity archive on this computer. Sync or import the archive before reading stock summaries.',
    whereUsed: 'Market Intelligence · Data Status',
  },
  {
    term: 'EXCHANGE_OBSERVED',
    label: 'Observed in exchange data',
    explanation: 'Value comes directly from published NSE exchange files or verified market feeds — not estimated or generated.',
    whereUsed: 'Market Intelligence · Indices',
  },
  {
    term: '1D_EOD',
    label: 'Daily historical data',
    explanation: 'Each data point represents one completed trading day after the market closes (not a live intraday price).',
    whereUsed: 'Market Intelligence · Chart Study',
  },
  {
    term: 'Insufficient history',
    label: 'Not enough historical sessions to calculate this reliably',
    explanation: 'Some measures (like a 20-day or 50-day average) need at least that many past trading days before showing a valid number.',
    whereUsed: 'Market Intelligence · Breadth',
  },
  {
    term: 'EMA / SMA',
    label: 'Moving averages (trend smoothing lines)',
    explanation: 'SMA averages closing prices equally. EMA gives more weight to recent sessions so it reacts a bit faster to recent price changes.',
    whereUsed: 'Chart Study',
  },
  {
    term: 'Volume',
    label: 'Number of shares traded',
    explanation: 'Higher volume shows more buying and selling activity during that period. Spot index prices do not have share volume.',
    whereUsed: 'Chart Study · Market Intelligence',
  },
  {
    term: 'VWAP',
    label: 'Volume-Weighted Average Price',
    explanation: 'Shows the average price traded during a session weighted by how many shares changed hands at each price.',
    whereUsed: 'Chart Study',
  },
  {
    term: 'RSI (14)',
    label: 'Momentum gauge (0 to 100)',
    explanation: 'Summarizes recent up-moves versus down-moves over 14 bars. It describes recent pace of change, not a guaranteed reversal.',
    whereUsed: 'Chart Study',
  },
  {
    term: 'MACD',
    label: 'Trend-momentum difference line',
    explanation: 'Tracks the gap between a faster (12-bar) and slower (26-bar) moving average to show whether momentum is strengthening or cooling.',
    whereUsed: 'Chart Study',
  },
];

const REASON_LABELS = {
  NORMALIZED_CM_EOD_UNAVAILABLE: 'Verified daily stock-market data is not available locally yet.',
  NO_DATA: 'No verified historical session data was returned for this source.',
  INSUFFICIENT_HISTORY: 'Not enough historical sessions to calculate this measure reliably.',
  UNAVAILABLE: 'Data is currently unavailable.',
  STALE: 'Saved data is behind the latest expected NSE trading session.',
  MANUAL_SYNC_ONLY_NO_SCHEDULER: 'Updates run manually (no background scheduler is active).',
  EOD_INCOMPLETE_OR_UNAVAILABLE: 'Official daily archive for the selected date is incomplete or missing.',
};

export function explainReasonCode(code) {
  const key = String(code || '').trim().toUpperCase();
  if (!key) return 'Data status is currently unavailable.';
  return REASON_LABELS[key] || `Data unavailable (${key}).`;
}

export function getStoredUxMode() {
  try {
    const val = typeof localStorage !== 'undefined' ? localStorage.getItem(UX_MODE_STORAGE_KEY) : null;
    return val === UX_MODE_ADVANCED ? UX_MODE_ADVANCED : UX_MODE_BEGINNER;
  } catch (_err) {
    return UX_MODE_BEGINNER;
  }
}

export function setStoredUxMode(mode) {
  const next = mode === UX_MODE_ADVANCED ? UX_MODE_ADVANCED : UX_MODE_BEGINNER;
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(UX_MODE_STORAGE_KEY, next);
    }
  } catch (_err) {
    // Ignore storage unavailability; keep in-memory mode active.
  }
  return next;
}

export function applyUxModeToDocument(mode) {
  const normalized = mode === UX_MODE_ADVANCED ? UX_MODE_ADVANCED : UX_MODE_BEGINNER;
  if (typeof document !== 'undefined' && document.body) {
    document.body.setAttribute('data-ux-mode', normalized);
  }
  return normalized;
}

/**
 * Produces strictly evidence-backed plain-English summary statements.
 * Never fabricates market direction, predictions, probabilities, or targets.
 */
export function buildBeginnerNarrative(report) {
  if (!report || report.status !== 'AVAILABLE') {
    const reasonText = explainReasonCode(report?.reason || 'NO_DATA');
    return {
      known: [
        'No verified daily stock-market archive is loaded for the selected source.',
        'Historical end-of-day data is separate from any live broker connection.',
      ],
      unknown: [
        'Today’s market breadth (rising vs falling stocks) cannot be measured without verified exchange data.',
        'Stock-level research rankings are paused until verified data is present.',
      ],
      interpretation:
        `${reasonText} Nothing is being estimated or filled in — TradeLens waits for verified exchange files.`,
      risks: [
        'Do not rely on an unavailable or stale archive to evaluate market conditions.',
        'Live intraday prices require an active broker session during NSE market hours (09:15–15:30 IST).',
      ],
    };
  }

  const ov = report.market_overview || {};
  const snap = ov.index_snapshot || {};
  const n50 = snap['Nifty 50'];
  const adv = ov.advances;
  const dec = ov.declines;
  const sessions = ov.available_history_sessions;
  const dma20 = ov.pct_above_20_sma;
  const shortlistCount = Array.isArray(report.opportunity_shortlist) ? report.opportunity_shortlist.length : 0;

  const known = [
    `Verified daily historical session loaded for ${report.session_date || 'selected date'} (not live intraday prices).`,
  ];
  if (n50 && n50.close !== undefined && n50.close !== null) {
    known.push(`Nifty 50 closed at ${n50.close} in exchange-observed daily data.`);
  }
  const hasPrevComparison =
    sessions !== null && sessions !== undefined
      ? sessions >= 2
      : !(adv === 0 && dec === 0);
  if (hasPrevComparison && adv !== null && adv !== undefined && dec !== null && dec !== undefined) {
    known.push(`${adv} eligible stocks rose and ${dec} fell in this session.`);
  }
  if (dma20 !== null && dma20 !== undefined) {
    known.push(`${dma20}% of eligible stocks closed above their 20-session average price.`);
  }

  const unknown = [];
  if (sessions === 0) {
    unknown.push('No historical trading sessions are available in this archive yet.');
  } else if (sessions === 1 || (!hasPrevComparison && adv === 0 && dec === 0)) {
    unknown.push('Previous-session comparisons (rising vs falling stocks and 1-day returns) are unavailable because only 1 historical session is loaded.');
  }
  if (ov.pct_above_5_sma === null || ov.pct_above_5_sma === undefined) {
    unknown.push('5-session average participation needs at least 5 trading sessions of history.');
  }
  if (dma20 === null || dma20 === undefined) {
    unknown.push('20-session average participation needs at least 20 trading sessions of history.');
  }
  if (ov.pct_above_50_sma === null || ov.pct_above_50_sma === undefined) {
    unknown.push('50-session trend breadth needs at least 50 trading sessions of history.');
  }
  unknown.push('Historical daily data does not reflect live intraday price movement or future outcomes.');

  let interpretation =
    'These observations summarize past exchange sessions only. Ranking scores help prioritize research — they are not probabilities of profit.';
  if (sessions === 0) {
    interpretation = 'No historical sessions are loaded in this archive yet, so market breadth and ranked opportunities cannot be calculated.';
  } else if (!hasPrevComparison || (adv === 0 && dec === 0)) {
    interpretation =
      sessions !== null && sessions !== undefined && sessions < 2
        ? `Only ${sessions} historical session is available in this archive, so previous-session comparisons (rising vs falling stocks and daily returns) are unavailable. At least 2 sessions are needed for advances/declines, 5 for short-term averages, and 20–21 for full breakout and delivery analysis.`
        : 'No eligible stocks had comparable day-over-day price changes in this session, so advancing vs declining participation could not be measured.';
  } else if (adv !== null && adv !== undefined && dec !== null && dec !== undefined) {
    if (adv > dec) {
      interpretation = `More stocks rose (${adv}) than fell (${dec}) in this historical session, showing broader upward participation. This describes that single session and does not predict the next session.`;
    } else if (dec > adv) {
      interpretation = `More stocks fell (${dec}) than rose (${adv}) in this historical session, showing broader selling pressure. This describes that single session and does not predict the next session.`;
    } else {
      interpretation = `An equal number of stocks rose (${adv}) and fell (${dec}) in this historical session, showing mixed participation.`;
    }
  }

  const risks = [
    `History depth is ${sessions ?? 'unknown'} session(s); shorter histories make trend comparisons less reliable.`,
    `${shortlistCount} stock(s) appear in the research shortlist — review missing evidence and liquidity exclusions before forming any view.`,
    'Historical EOD data is not a live trading feed and does not guarantee future performance.',
  ];
  if ((ov.zero_or_missing_volume_count || 0) > 0) {
    risks.push(`${ov.zero_or_missing_volume_count} symbol(s) had zero or missing volume and were flagged for liquidity risk.`);
  }

  return { known, unknown, interpretation, risks };
}

/**
 * Separates broker authentication, WebSocket transport, and fresh live-tick delivery.
 * Never conflates "authenticated" with "receiving live ticks".
 */
export function formatBrokerFeedSummary(signals) {
  const sig = signals && typeof signals === 'object' ? signals : {};
  const auth = String(sig.broker_auth_status || 'EXPLICIT_AUTH_REQUIRED').toUpperCase();
  const transport = String(sig.transport_status || 'SOCKET_DISCONNECTED').toUpperCase();
  const freshness = String(sig.market_data_freshness || 'UNAVAILABLE').toUpperCase();
  const delivery = String(sig.market_data_delivery_status || '').toUpperCase();
  const inHours = sig.in_trading_hours === true;

  if (auth !== 'AUTHENTICATED' && auth !== 'CONNECTED') {
    return {
      compactLabel: 'Broker: Not signed in',
      tileLabel: 'Signed out',
      tileDetail: 'Sign in via Access Gate for quotes',
      tone: 'muted',
    };
  }
  if (transport !== 'SOCKET_CONNECTED') {
    return {
      compactLabel: 'Broker: Signed in · Feed disconnected',
      tileLabel: 'Signed in (No stream)',
      tileDetail: 'Auth active; WebSocket not connected',
      tone: 'amber',
    };
  }
  if (freshness === 'FRESH' || freshness === 'LIVE') {
    return {
      compactLabel: 'Broker: Live ticks active',
      tileLabel: 'Live ticks active',
      tileDetail: 'Fresh exchange ticks arriving',
      tone: 'emerald',
    };
  }
  if (!inHours || delivery === 'OUTSIDE_TRADING_HOURS') {
    return {
      compactLabel: 'Broker: Connected · Market closed (no live ticks)',
      tileLabel: 'Connected · Market closed',
      tileDetail: 'No fresh live ticks outside NSE hours',
      tone: 'amber',
    };
  }
  return {
    compactLabel: 'Broker: Connected · Waiting for fresh ticks',
    tileLabel: 'Connected (No fresh ticks)',
    tileDetail: freshness === 'STALE' ? 'Last tick is stale (>15s TTL)' : 'Stream open; awaiting live ticks',
    tone: 'amber',
  };
}

/**
 * Formats an index card provenance label clearly distinguishing live, snapshot, and historical EOD.
 * Never invents missing timestamps or provenance.
 */
export function formatIndexProvenanceLabel(idx) {
  const status = String(idx?.presentation_status || idx?.data_status || 'UNAVAILABLE').toUpperCase();
  const source = String(idx?.data_source || idx?.source || '').toUpperCase();
  const sourcePretty = source === 'WEBSOCKET_V2'
    ? 'Broker stream'
    : (source === 'PUBLIC_NSE_EOD' ? 'NSE EOD archive' : (source || 'Source unavailable'));

  if (status === 'LIVE') {
    return { label: `LIVE · ${sourcePretty}`, isLive: true, isStale: false };
  }
  if (status === 'LAST_RECEIVED') {
    const closed = idx?.market_session_status && idx.market_session_status !== 'REGULAR_SESSION';
    return {
      label: closed ? `LAST SNAPSHOT (Market closed · ${sourcePretty})` : `LAST SNAPSHOT (Not live · ${sourcePretty})`,
      isLive: false,
      isStale: true,
    };
  }
  if (status === 'LAST_CLOSE') {
    return { label: `PREVIOUS CLOSE (${sourcePretty})`, isLive: false, isStale: true };
  }
  if (status === 'HISTORICAL_EOD') {
    const dt = idx?.session_date ? ` · ${idx.session_date}` : '';
    return { label: `HISTORICAL DAILY (${sourcePretty}${dt})`, isLive: false, isStale: true };
  }
  return { label: status, isLive: false, isStale: false };
}
