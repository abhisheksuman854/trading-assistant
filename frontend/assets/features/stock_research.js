/**
 * TradeLens AI — Evidence-Driven, Beginner-First Stock Research Model (Lesson 11.6.29).
 * Uses ONLY real backend fields from Market Intelligence / Scanner payloads.
 * Never fabricates company descriptions, fundamentals, triggers, prices, targets, or probabilities.
 */

function escapeHtml(val) {
  return String(val ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
    .replace(/`/g, '&#96;');
}

function finiteOrNull(v) {
  if (v === null || v === undefined || v === '' || typeof v === 'boolean') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

const RISK_PLAIN_MAP = {
  WEAK_MARKET_BREADTH: 'Fewer stocks across the market are rising, so individual breakouts fail more often.',
  INSUFFICIENT_RISK_HISTORY: 'Not enough past sessions to measure normal daily price swings (ATR 14).',
  ATR_EXTENSION: 'Price has moved far above its recent average swing range, raising pullback risk.',
  EXTREME_DAILY_MOVE: 'Large single-day price move can reverse sharply if interest fades.',
  LARGE_OVERNIGHT_GAP: 'Wide jump from the previous close increases near-term price uncertainty.',
  LOW_LIQUIDITY: 'Lower trading activity makes buying/selling prices less reliable.',
  MISSING_LIQUIDITY_EVIDENCE: 'Volume or turnover data is missing, so ease of trading cannot be confirmed.',
  IDENTITY_AMBIGUOUS: 'Conflicting security IDs (ISIN) prevent reliable cross-day comparisons.',
  AMBIGUOUS_DELIVERY_JOIN: 'Delivery data could not be matched uniquely to this stock.',
  MISSING_DELIVERY: 'Delivery participation data is not available for this session.',
  UNVERIFIED_DELIVERY: 'Delivery percentage could not be verified against historical baselines.',
  UNCONFIRMED_LOW_VOLUME_BREAKOUT: 'Price crossed a prior high, but trading volume did not expand above normal.',
  SUSPICIOUS_CA_DISCONTINUITY: 'A sharp price jump may be an unverified corporate action (split/bonus).',
};

const UNAVAILABLE_PLAIN_MAP = {
  SMA_20: '20-session average price needs at least 20 historical trading days.',
  SMA_50: '50-session average price needs at least 50 historical trading days.',
  ATR_14: '14-session volatility range needs at least 15 historical trading days.',
  DELIVERY_20D: 'Delivery baseline comparison needs 21 verified delivery sessions.',
  VOLUME_BASELINE: 'Volume expansion needs sufficient trailing trading-day history.',
  BREAKOUT_20D: '20-day breakout check needs at least 20 prior sessions.',
};

/**
 * Builds the 6-section evidence model from a real stock row & parent report.
 * Preserves null/missing values (never substitutes 0).
 */
export function buildStockResearchModel(row, report = null) {
  if (!row || typeof row !== 'object') {
    return null;
  }
  const sourceArchive = report?.archive_source || row?.provenance?.archive_source || 'PUBLIC_NSE_EOD';
  const sessionDate = row.session_date || report?.session_date || null;
  const freshness = String(report?.data_freshness || row?.data_freshness || 'HISTORICAL_EOD').toUpperCase();
  const isLive = freshness === 'LIVE';
  const exchange = row.exchange || 'NSE';
  const segment = row.segment || 'CM (Equity)';
  const closeVal = finiteOrNull(row.close);
  const dailyPct = finiteOrNull(row.daily_change_pct);
  const ret5d = finiteOrNull(row.ret_5d_pct);
  const sma20 = finiteOrNull(row.sma_20);
  const sma5 = finiteOrNull(row.sma_5);
  const volRatio = finiteOrNull(row.volume_ratio);
  const delivPct = finiteOrNull(row.delivery_pct);
  const relDelivPp = finiteOrNull(row.relative_delivery_vs_avg_pct_points);
  const priorHigh = finiteOrNull(row.prior_window_high);
  const breakoutStatus = row.breakout_20d_status || null;
  const delivState = String(row.delivery_evidence_state || 'UNAVAILABLE').toUpperCase();
  const score = finiteOrNull(row.total_score);

  // A. Company Overview (strictly factual — never invent descriptions/sector/market cap)
  const overview = {
    symbol: row.symbol || 'UNKNOWN',
    isin: row.isin || null,
    instrumentType: row.instrument_type || 'OPERATING_EQUITY',
    exchange,
    segment,
    source: sourceArchive,
    observationDate: sessionDate,
    freshnessLabel: isLive ? 'Live feed' : 'Historical daily data (not live)',
    companyName: row.company_name || null,
    sector: row.sector || null,
    industry: row.industry || null,
    businessDescription: row.business_description || null,
    marketCap: finiteOrNull(row.market_cap),
    missingProfileNote:
      !row.business_description && !row.sector
        ? 'Verified company profile, business description, sector, and market cap are not included in the Public NSE EOD archive.'
        : null,
  };

  // B. Why This Stock Appeared (only real evidence-backed triggers)
  const triggers = [];
  if (breakoutStatus && !breakoutStatus.startsWith('UNAVAILABLE') && priorHigh !== null && closeVal !== null) {
    triggers.push({
      label: 'Price vs prior 20-session high',
      value: `Close ₹${closeVal} vs prior high ₹${priorHigh}`,
      reference: 'Prior 20 trading sessions',
      source: sourceArchive,
      date: sessionDate,
      explanation: breakoutStatus.includes('CONFIRMED')
        ? 'The closing price finished above its previously observed 20-session high.'
        : `Breakout status recorded as ${breakoutStatus}.`,
    });
  }
  if (volRatio !== null) {
    triggers.push({
      label: 'Trading activity vs normal',
      value: `${volRatio.toFixed(2)}x trailing baseline`,
      reference: 'Trailing session volume baseline',
      source: sourceArchive,
      date: sessionDate,
      explanation: volRatio >= 1.5
        ? 'More shares traded in this session than the stock’s usual recent baseline.'
        : 'Trading volume was measured against its recent baseline.',
    });
  }
  if (closeVal !== null && sma20 !== null) {
    const above = closeVal > sma20;
    triggers.push({
      label: 'Price vs 20-session average',
      value: `₹${closeVal} vs ₹${sma20}`,
      reference: 'Last 20 trading sessions',
      source: sourceArchive,
      date: sessionDate,
      explanation: above
        ? 'The closing price is above its 20-session average closing price. This describes past strength, not a future guarantee.'
        : 'The closing price is at or below its 20-session average closing price.',
    });
  }
  if (delivPct !== null && delivState === 'MEASURED') {
    triggers.push({
      label: 'Delivery participation observed',
      value: `${delivPct.toFixed(2)}%${relDelivPp !== null ? ` (${relDelivPp >= 0 ? '+' : ''}${relDelivPp.toFixed(2)} pp vs avg)` : ''}`,
      reference: 'Verified NSE delivery archive',
      source: sourceArchive,
      date: sessionDate,
      explanation: 'Share of traded volume marked for actual delivery (rather than intraday squaring off).',
    });
  }

  // C. What Looks Positive (grouped evidence with Strong / Weak / Mixed / Insufficient)
  const priceStrength = dailyPct === null
    ? 'Insufficient'
    : (dailyPct > 0 && (ret5d === null || ret5d > 0) ? 'Strong' : (dailyPct < 0 && (ret5d !== null && ret5d < 0) ? 'Weak' : 'Mixed'));
  const volumeStrength = volRatio === null ? 'Insufficient' : (volRatio >= 1.5 ? 'Strong' : (volRatio >= 1.0 ? 'Mixed' : 'Weak'));
  const trendStrength = (closeVal === null || sma20 === null)
    ? 'Insufficient'
    : (closeVal > sma20 && (sma5 === null || sma5 >= sma20) ? 'Strong' : (closeVal < sma20 ? 'Weak' : 'Mixed'));
  const delivStrength = delivState !== 'MEASURED' || delivPct === null
    ? 'Insufficient'
    : (relDelivPp !== null && relDelivPp > 3 ? 'Strong' : (relDelivPp !== null && relDelivPp < -3 ? 'Weak' : 'Mixed'));

  const evidenceGroups = [
    {
      group: 'Price behaviour',
      strength: priceStrength,
      observed: closeVal !== null
        ? `Close ₹${closeVal} (1-day: ${dailyPct !== null ? `${dailyPct >= 0 ? '+' : ''}${dailyPct.toFixed(2)}%` : 'Unavailable'}, 5-day: ${ret5d !== null ? `${ret5d >= 0 ? '+' : ''}${ret5d.toFixed(2)}%` : 'Unavailable'})`
        : 'Closing price unavailable.',
      whyItMatters: 'Shows how the stock moved recently in verified exchange data.',
    },
    {
      group: 'Trading activity',
      strength: volumeStrength,
      observed: volRatio !== null ? `${volRatio.toFixed(2)}x trailing baseline volume` : 'Volume baseline unavailable (not enough history).',
      whyItMatters: 'Stronger participation shows broader activity behind a price move.',
    },
    {
      group: 'Trend and momentum',
      strength: trendStrength,
      observed: (closeVal !== null && sma20 !== null)
        ? `Price ₹${closeVal} vs 20-session avg ₹${sma20}${sma5 !== null ? ` (5-session avg ₹${sma5})` : ''}`
        : '20-session average unavailable (insufficient history).',
      whyItMatters: 'Compares the latest price to recent average closes to describe trend context.',
    },
    {
      group: 'Delivery participation',
      strength: delivStrength,
      observed: delivPct !== null
        ? `${delivPct.toFixed(2)}% delivery${relDelivPp !== null ? ` (${relDelivPp >= 0 ? '+' : ''}${relDelivPp.toFixed(2)} pp vs 20d avg)` : ''}`
        : 'Verified delivery data unavailable.',
      whyItMatters: 'Higher delivery means more shares changed hands beyond intraday trading; alone it does not guarantee upside.',
    },
    {
      group: 'Company fundamentals',
      strength: row.fundamentals_available === true ? 'Mixed' : 'Insufficient',
      observed: row.fundamentals_available === true
        ? 'Verified fundamental summary attached.'
        : 'Company financial statements and valuation ratios are not available in this archive.',
      whyItMatters: 'Financial health helps separate lasting businesses from short-term price swings.',
    },
    {
      group: 'Derivatives activity (F&O)',
      strength: row.fo_oi_available === true ? 'Mixed' : 'Insufficient',
      observed: row.fo_oi_available === true
        ? 'Verified F&O open-interest observation attached.'
        : 'F&O open-interest data is not available for this stock in the current view.',
      whyItMatters: 'Derivatives positioning adds context for F&O-eligible stocks when verified.',
    },
  ];

  // D. What Could Go Wrong (observed risks vs general educational note)
  const riskFlags = Array.isArray(row.risk_flags) ? row.risk_flags : [];
  const observedRisks = riskFlags.map((flag) => ({
    code: String(flag),
    plain: RISK_PLAIN_MAP[flag] || 'Flagged by TradeLens deterministic checks; inspect technical details.',
  }));

  // E. What Is Missing (mandatory — never hide missing fields or turn them into zero)
  const missingItems = [];
  const rawUnavail = Array.isArray(row.unavailable_evidence) ? row.unavailable_evidence : [];
  rawUnavail.forEach((code) => {
    missingItems.push({
      code: String(code),
      explanation: UNAVAILABLE_PLAIN_MAP[code] || 'Insufficient verified history or source entry for this measure.',
    });
  });
  if (!row.business_description && !row.sector) {
    missingItems.push({
      code: 'COMPANY_PROFILE',
      explanation: 'Company description, sector, industry, and market capitalization are unavailable in the EOD archive.',
    });
  }
  if (row.fundamentals_available !== true) {
    missingItems.push({
      code: 'FUNDAMENTALS',
      explanation: 'Company financial information (earnings, debt, valuation) is not available here.',
    });
  }
  if (row.fo_oi_available !== true) {
    missingItems.push({
      code: 'FO_OPEN_INTEREST',
      explanation: 'F&O open-interest data is not available for this stock in the current archive.',
    });
  }
  if (!isLive) {
    missingItems.push({
      code: 'LIVE_INTRADAY_FEED',
      explanation: 'Live intraday price data is separate from this historical daily snapshot.',
    });
  }

  // F. What Should I Monitor Next? (evidence-based checklist, zero invented targets/stops)
  const monitorChecklist = [];
  if (priorHigh !== null) {
    monitorChecklist.push(`Whether the closing price stays above the observed prior high (₹${priorHigh}) in upcoming sessions.`);
  } else if (sma20 !== null) {
    monitorChecklist.push(`Whether price remains above its 20-session average (₹${sma20}) over the next few sessions.`);
  }
  if (volRatio !== null) {
    monitorChecklist.push('Whether trading volume stays elevated or drops back to normal.');
  }
  if (delivState === 'MEASURED') {
    monitorChecklist.push('Whether verified delivery participation remains consistent across subsequent sessions.');
  } else {
    monitorChecklist.push('Wait until enough verified delivery history is available before treating delivery as confirmed.');
  }
  monitorChecklist.push('Check the next verified daily session after NSE closes to see whether today’s evidence holds or reverses.');

  return {
    overview,
    triggers,
    evidenceGroups,
    observedRisks,
    generalRiskNote: 'Research rankings describe past exchange observations and are not probabilities of profit or buy/sell instructions.',
    missingItems,
    monitorChecklist,
    scoreSummary: score !== null
      ? {
          score,
          scoringVersion: row.scoring_version || 'v2_continuous_causal',
          explanation: 'Relative ranking score combining available trend, breakout, volume, and delivery inputs. Not a probability of profit.',
        }
      : null,
  };
}

function strengthBadgeClass(strength) {
  const s = String(strength || 'Insufficient').toLowerCase();
  if (s === 'strong') return 'border-emerald-500/30 bg-emerald-500/10 text-emerald-400';
  if (s === 'weak') return 'border-rose-500/30 bg-rose-500/10 text-rose-400';
  if (s === 'mixed') return 'border-amber-500/30 bg-amber-500/10 text-amber-400';
  return 'border-slate-500/30 bg-slate-500/10 text-slate-400';
}

export function renderBeginnerStockResearchHtml(model) {
  if (!model) {
    return '<div class="md:col-span-2 text-xs text-theme-secondary">Stock research data is unavailable.</div>';
  }
  const ov = model.overview;
  return `
    <div id="srBeginnerStory" class="beg-only md:col-span-2 space-y-3 text-xs">
      <!-- A. Company Overview -->
      <section id="srSectionOverview" class="border border-theme rounded-lg p-3.5 space-y-1.5">
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-theme pb-1.5">
          <h3 class="font-bold text-theme-primary">A. Company Overview</h3>
          <span class="text-[10px] font-mono text-theme-secondary">${escapeHtml(ov.exchange)} · ${escapeHtml(ov.segment)} · ${escapeHtml(ov.freshnessLabel)}</span>
        </div>
        <div class="text-theme-primary font-semibold">${escapeHtml(ov.companyName || ov.symbol)} <span class="font-mono font-normal text-theme-secondary">(${escapeHtml(ov.symbol)}${ov.isin ? ` · ${escapeHtml(ov.isin)}` : ''})</span></div>
        ${ov.businessDescription ? `<p class="text-theme-secondary leading-relaxed">${escapeHtml(ov.businessDescription)}</p>` : ''}
        ${ov.sector || ov.industry ? `<div class="text-[11px] text-theme-secondary">Sector: ${escapeHtml(ov.sector || 'Unavailable')} · Industry: ${escapeHtml(ov.industry || 'Unavailable')}</div>` : ''}
        ${ov.missingProfileNote ? `<p class="text-[11px] text-amber-400">${escapeHtml(ov.missingProfileNote)}</p>` : ''}
        <div class="text-[10px] text-theme-secondary">Source: ${escapeHtml(ov.source)} · Observation date: ${escapeHtml(ov.observationDate || 'Unavailable')}</div>
      </section>

      <!-- B. Why This Stock Appeared -->
      <section id="srSectionTriggers" class="border border-theme rounded-lg p-3.5 space-y-2">
        <h3 class="font-bold text-theme-primary border-b border-theme pb-1.5">B. Why This Stock Appeared</h3>
        ${model.triggers.length
          ? model.triggers.map((t) => `
              <div class="sub-card-theme border border-theme rounded-md p-2.5 space-y-0.5">
                <div class="flex flex-wrap items-center justify-between gap-1">
                  <span class="font-semibold text-theme-primary">${escapeHtml(t.label)}</span>
                  <span class="font-mono text-[11px] text-sky-400">${escapeHtml(t.value)}</span>
                </div>
                <p class="text-[11px] text-theme-secondary">${escapeHtml(t.explanation)}</p>
                <div class="text-[10px] text-theme-secondary">Reference: ${escapeHtml(t.reference)} · ${escapeHtml(t.source)} · ${escapeHtml(t.date || 'Date unavailable')}</div>
              </div>
            `).join('')
          : '<div class="text-[11px] text-theme-secondary">No verified trigger observations are available for this session.</div>'}
        ${model.scoreSummary
          ? `<div class="text-[11px] text-theme-secondary pt-1 border-t border-theme">Research ranking score: <b class="text-theme-primary">${model.scoreSummary.score.toFixed(2)}/100</b> — ${escapeHtml(model.scoreSummary.explanation)}</div>`
          : ''}
      </section>

      <!-- C. What Looks Positive -->
      <section id="srSectionPositive" class="border border-theme rounded-lg p-3.5 space-y-2">
        <h3 class="font-bold text-theme-primary border-b border-theme pb-1.5">C. What Looks Positive (Evidence Summary)</h3>
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
          ${model.evidenceGroups.map((g) => `
            <div class="sub-card-theme border border-theme rounded-md p-2.5 space-y-1">
              <div class="flex items-center justify-between gap-1.5">
                <span class="font-semibold text-theme-primary">${escapeHtml(g.group)}</span>
                <span class="px-1.5 py-0.5 rounded border text-[10px] font-semibold ${strengthBadgeClass(g.strength)}">${escapeHtml(g.strength)}</span>
              </div>
              <div class="text-[11px] text-theme-primary">${escapeHtml(g.observed)}</div>
              <div class="text-[10px] text-theme-secondary">${escapeHtml(g.whyItMatters)}</div>
            </div>
          `).join('')}
        </div>
      </section>

      <!-- D. What Could Go Wrong -->
      <section id="srSectionRisks" class="border border-amber-500/30 rounded-lg p-3.5 space-y-2">
        <h3 class="font-bold text-theme-primary border-b border-theme pb-1.5">D. What Could Go Wrong</h3>
        ${model.observedRisks.length
          ? model.observedRisks.map((r) => `
              <div class="rounded border border-amber-500/30 bg-amber-500/5 p-2 text-[11px]">
                <span class="font-semibold text-amber-400">Observed risk:</span> ${escapeHtml(r.plain)}
              </div>
            `).join('')
          : '<div class="text-[11px] text-emerald-400">No specific risk flags were triggered in the available session data.</div>'}
        <p class="text-[10px] text-theme-secondary pt-1 border-t border-theme"><b>General note:</b> ${escapeHtml(model.generalRiskNote)}</p>
      </section>

      <!-- E. What Is Missing -->
      <section id="srSectionMissing" class="border border-theme rounded-lg p-3.5 space-y-1.5">
        <h3 class="font-bold text-theme-primary border-b border-theme pb-1.5">E. What Is Missing</h3>
        <ul class="space-y-1 text-[11px] text-theme-secondary">
          ${model.missingItems.map((m) => `<li>• <span class="font-semibold text-theme-primary">${escapeHtml(m.code)}:</span> ${escapeHtml(m.explanation)}</li>`).join('')}
        </ul>
      </section>

      <!-- F. What Should I Monitor Next? -->
      <section id="srSectionMonitor" class="border border-theme rounded-lg p-3.5 space-y-1.5">
        <h3 class="font-bold text-theme-primary border-b border-theme pb-1.5">F. What Should I Monitor Next?</h3>
        <ul class="space-y-1 text-[11px] text-theme-secondary">
          ${model.monitorChecklist.map((c) => `<li>☐ ${escapeHtml(c)}</li>`).join('')}
        </ul>
        <p class="text-[10px] text-theme-secondary pt-1">Research checklist only — not an automated trading instruction, target, or stop-loss.</p>
      </section>
    </div>
  `;
}
