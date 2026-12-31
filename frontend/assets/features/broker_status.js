import { apiFetch } from '/assets/core/api.js';

function escapeHtml(val) {
  return String(val ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
    .replace(/`/g, '&#96;');
}

function formatTs(iso) {
  if (!iso) return 'Unavailable';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleString('en-IN', { hour12: false });
}

function formatAuthTs(iso) {
  if (!iso) return 'None in current runtime';
  return formatTs(iso);
}

function deriveAuthBadge(provider) {
  const conn = String(provider?.connection_state || 'NOT_CONFIGURED').toUpperCase();
  const diag = (provider && typeof provider.diagnostics === 'object' && provider.diagnostics) ? provider.diagnostics : {};
  if (diag.auth_expired === true) {
    return { label: 'SESSION_EXPIRED', cls: 'bg-amber-500/10 text-amber-400 border-amber-500/30' };
  }
  if (conn === 'ERROR') {
    return { label: 'ERROR', cls: 'bg-rose-500/10 text-rose-400 border-rose-500/30' };
  }
  if (provider?.authenticated === true || conn === 'AUTHENTICATED' || conn === 'CONNECTED') {
    return { label: 'AUTHENTICATED', cls: 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30' };
  }
  if (conn === 'AUTH_REQUIRED' && diag.ready_for_authentication === true) {
    return { label: 'READY_FOR_AUTHENTICATION', cls: 'bg-sky-500/10 text-sky-400 border-sky-500/30' };
  }
  if (conn === 'AUTH_REQUIRED') {
    return { label: 'AUTH_REQUIRED', cls: 'bg-amber-500/10 text-amber-400 border-amber-500/30' };
  }
  return { label: 'NOT_CONFIGURED', cls: 'bg-slate-500/10 text-slate-400 border-slate-700' };
}

function derivePortfolioBadge(provider) {
  const caps = (provider && typeof provider.capabilities === 'object' && provider.capabilities) ? provider.capabilities : {};
  const canPortfolio = caps.portfolio_holdings === 'SUPPORTED' || caps.open_positions === 'SUPPORTED';
  if (provider?.authenticated === true && canPortfolio) {
    return { label: 'PORTFOLIO_AVAILABLE', cls: 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30' };
  }
  return { label: 'PORTFOLIO_UNAVAILABLE', cls: 'bg-slate-500/10 text-slate-400 border-slate-700' };
}

function deriveDataBadge(provider) {
  const conn = String(provider?.connection_state || 'NOT_CONFIGURED').toUpperCase();
  if (provider?.data_connected === true && conn === 'CONNECTED') {
    return { label: 'CONNECTED', cls: 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30' };
  }
  if (conn === 'NOT_CONFIGURED') {
    return { label: 'NOT_CONFIGURED', cls: 'bg-slate-500/10 text-slate-400 border-slate-700' };
  }
  if (conn === 'DISCONNECTED' || conn === 'AUTHENTICATED') {
    return { label: 'DISCONNECTED', cls: 'bg-amber-500/10 text-amber-400 border-amber-500/30' };
  }
  if (conn === 'UNKNOWN') {
    return { label: 'UNKNOWN', cls: 'bg-slate-500/10 text-slate-400 border-slate-700' };
  }
  return { label: 'UNAVAILABLE', cls: 'bg-amber-500/10 text-amber-400 border-amber-500/30' };
}

function capabilityBadgeClass(state) {
  const s = String(state || 'NOT_VERIFIED').toUpperCase();
  if (s === 'SUPPORTED') return 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30';
  if (s === 'NOT_CONFIGURED' || s === 'NOT_VERIFIED') return 'bg-amber-500/10 text-amber-400 border-amber-500/30';
  if (s === 'UNSUPPORTED') return 'bg-slate-500/10 text-slate-400 border-slate-700';
  return 'bg-slate-500/10 text-slate-400 border-slate-700';
}

function freshnessBadgeClass(freshness) {
  const f = String(freshness || 'UNAVAILABLE').toUpperCase();
  if (f === 'LIVE' || f === 'FRESH') return 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30';
  if (f === 'STALE') return 'bg-amber-500/10 text-amber-400 border-amber-500/30';
  return 'bg-slate-500/10 text-slate-400 border-slate-700';
}

const CORE_CAPABILITY_ROWS = [
  ['live_quotes', 'Live Quotes'],
  ['historical_candles', 'Historical Candles'],
  ['portfolio_holdings', 'Portfolio Holdings'],
  ['open_positions', 'Open Positions'],
];

const PREFERRED_PURPOSES = [
  { key: 'live_quotes', label: 'Live Quotes' },
  { key: 'historical_candles', label: 'Historical Candles' },
  { key: 'portfolio_holdings', label: 'Portfolio Holdings' },
  { key: 'open_positions', label: 'Open Positions' },
];

function formatProviderReason(provider, ownerAuthInfo) {
  const pid = String(provider?.provider_id || '').toLowerCase();
  const conn = String(provider?.connection_state || '').toUpperCase();
  const raw = String(provider?.reason || 'Status reported by backend.');
  const ownerStatus = String(ownerAuthInfo?.status || 'required').toLowerCase();
  if (pid === 'angel_one' && conn === 'AUTH_REQUIRED' && provider?.authenticated !== true) {
    if (ownerStatus === 'authorized') {
      return "TradeLens Owner Auth is authorized. Click 'Authenticate Angel One' below to start your broker session.";
    }
    return "Unlock TradeLens Owner Auth above, then click 'Authenticate Angel One' to start your broker session.";
  }
  return raw;
}

const READINESS_EXPLANATIONS = {
  AUTH_REQUIRED: 'Connect your broker manually before requesting broker-provided data.',
  RATE_LIMITED: 'Historical candle requests are temporarily restricted by the provider.',
  CACHED: 'Previously retrieved candles are available locally; this does not mean they are fresh or live.',
  INCOMPLETE: 'Required candle data is missing.',
  UNAVAILABLE: 'No validated candles are currently available.',
  STALE: 'Data exists but is not recent enough to be considered fresh.',
};

export function formatCandleReadinessSummary(candleReadiness) {
  if (!candleReadiness || typeof candleReadiness !== 'object') {
    return {
      scannerReadiness: 'UNAVAILABLE',
      cacheStatus: 'UNAVAILABLE',
      dataFreshness: 'UNAVAILABLE',
      availableCandleCount: 0,
      lastCandleTimestamp: null,
      symbol: null,
      timeframe: null,
      provider: null,
      exchange: null,
      dataSource: null,
      isComplete: false,
      explanation: READINESS_EXPLANATIONS.UNAVAILABLE,
    };
  }
  const readiness = String(candleReadiness.scanner_readiness || 'UNAVAILABLE').toUpperCase();
  const freshness = readiness === 'CACHED' ? 'STALE' : String(candleReadiness.data_freshness || 'UNAVAILABLE').toUpperCase();
  const explanation =
    candleReadiness.unavailable_reason ||
    READINESS_EXPLANATIONS[readiness] ||
    READINESS_EXPLANATIONS.UNAVAILABLE;
  return {
    scannerReadiness: readiness,
    cacheStatus: String(candleReadiness.cache_status || 'UNAVAILABLE').toUpperCase(),
    dataFreshness: freshness,
    availableCandleCount: Number.isFinite(Number(candleReadiness.available_candle_count))
      ? Number(candleReadiness.available_candle_count)
      : 0,
    lastCandleTimestamp: candleReadiness.last_candle_timestamp || null,
    symbol: candleReadiness.symbol || null,
    timeframe: candleReadiness.timeframe || null,
    provider: candleReadiness.provider || null,
    exchange: candleReadiness.exchange || null,
    dataSource: candleReadiness.data_source || null,
    isComplete: Boolean(candleReadiness.is_complete),
    explanation,
  };
}

export function deriveProviderActionState(provider) {
  const pid = String(provider?.provider_id || '').toLowerCase();
  const conn = String(provider?.connection_state || 'NOT_CONFIGURED').toUpperCase();
  const caps = (provider && typeof provider.capabilities === 'object' && provider.capabilities) ? provider.capabilities : {};
  const diag = (provider && typeof provider.diagnostics === 'object' && provider.diagnostics) ? provider.diagnostics : {};
  const isAuth = provider?.authenticated === true;
  const authCap = String(caps.authentication || 'NOT_CONFIGURED').toUpperCase();

  if (pid === 'angel_one') {
    if (isAuth) {
      return {
        canConnect: false,
        connectLabel: 'Connected',
        connectReason: 'Angel One session already authenticated.',
        canDisconnect: true,
        disconnectLabel: 'Disconnect',
        disconnectReason: 'Clear local Angel One JWT/WebSocket session without touching other brokers.',
        limitations: [
          'Portfolio holdings capability is UNSUPPORTED in this adapter.',
          'Feed transitions to CONNECTED only when WebSocket ticks arrive inside active NSE hours.',
        ],
      };
    }
    const configured = conn !== 'NOT_CONFIGURED' && authCap === 'SUPPORTED';
    return {
      canConnect: configured,
      connectLabel: 'Authenticate Angel One',
      connectReason: configured
        ? 'Explicitly authenticates SmartAPI session using Home Mac backend credentials.'
        : (provider?.reason || 'Angel One backend credentials are not configured in .env.'),
      canDisconnect: false,
      disconnectLabel: 'Disconnect',
      disconnectReason: 'No active Angel One session.',
      limitations: [
        'Explicit authentication required after every restart (no auto-login on startup).',
        'Portfolio holdings capability is UNSUPPORTED in this adapter.',
      ],
    };
  }

  if (pid === 'groww') {
    if (isAuth) {
      return {
        canConnect: false,
        connectLabel: 'Authenticated',
        connectReason: 'Groww session already active in memory.',
        canDisconnect: true,
        disconnectLabel: 'Disconnect',
        disconnectReason: 'Clear local in-memory Groww session only.',
        limitations: [
          'Live market data is NOT_CONFIGURED on the ₹0 tier; capability verification for holdings/positions remains explicit.',
        ],
      };
    }
    const canAuth = conn === 'AUTH_REQUIRED' && authCap === 'SUPPORTED' && (diag.ready_for_authentication === true || diag.auth_expired === true);
    return {
      canConnect: canAuth,
      connectLabel: 'Authenticate Groww',
      connectReason: canAuth
        ? 'Explicitly authenticates Groww API-key session on backend without calling portfolio endpoints.'
        : (provider?.reason || 'Groww GROWW_API_KEY and GROWW_API_SECRET are not configured on backend.'),
      canDisconnect: false,
      disconnectLabel: 'Disconnect',
      disconnectReason: 'No active Groww session.',
      limitations: [
        conn === 'NOT_CONFIGURED'
          ? 'Configure GROWW_API_KEY and GROWW_API_SECRET in backend .env to enable explicit authentication.'
          : 'Portfolio endpoints are never invoked automatically on page load.',
      ],
    };
  }

  if (pid === 'zerodha') {
    if (isAuth) {
      return {
        canConnect: false,
        connectLabel: 'Authenticated',
        connectReason: 'Zerodha Personal session active in memory.',
        canDisconnect: true,
        disconnectLabel: 'Disconnect',
        disconnectReason: 'Clear local in-memory Zerodha session only.',
        limitations: [
          'Zerodha Personal free tier excludes live quotes, WebSocket ticks, and historical candles.',
        ],
      };
    }
    return {
      canConnect: false,
      connectLabel: 'Connect Disabled',
      connectReason:
        authCap !== 'SUPPORTED' || conn === 'NOT_CONFIGURED'
          ? (provider?.reason || 'Zerodha Kite authentication is NOT_CONFIGURED; no external login workflow is active.')
          : 'Zerodha interactive OAuth flow is disabled until configuration is verified.',
      canDisconnect: false,
      disconnectLabel: 'Disconnect',
      disconnectReason: 'No active Zerodha session.',
      limitations: [
        'authentication=NOT_CONFIGURED: keep NOT_CONFIGURED until backend configuration and verified flow are completed.',
        'Live quotes, WebSocket ticks, and historical candles are NOT_CONFIGURED on ₹0 Personal tier.',
      ],
    };
  }

  return {
    canConnect: false,
    connectLabel: 'Connect Unavailable',
    connectReason: 'Provider action is not supported.',
    canDisconnect: false,
    disconnectLabel: 'Disconnect',
    disconnectReason: 'Provider disconnect unavailable.',
    limitations: [],
  };
}

export function createBrokerStatusController(options = {}) {
  const onOwnerAuthRequired = typeof options.onOwnerAuthRequired === 'function' ? options.onOwnerAuthRequired : null;
  const onBrokerAuthChanged = typeof options.onBrokerAuthChanged === 'function' ? options.onBrokerAuthChanged : null;
  const getOwnerAuthState = typeof options.getOwnerAuthState === 'function'
    ? options.getOwnerAuthState
    : () => ({ status: 'required' });

  const state = {
    requestSeq: 0,
    coverageRequestSeq: 0,
    preferenceRequestSeq: 0,
    loading: false,
    actionBusy: false,
    lastSuccessPayload: null,
    lastCoveragePayload: null,
    lastCoverageBroker: null,
    lastRefreshedUtc: null,
    lastError: null,
  };

  function renderOwnerAuthSummary(overrideState = null) {
    const badge = document.getElementById('brokersOwnerAuthBadge');
    const detail = document.getElementById('brokersOwnerAuthDetail');
    const unlockBtn = document.getElementById('brokersUnlockOwnerBtn');
    const lockBtn = document.getElementById('brokersLockOwnerBtn');
    const info = overrideState || getOwnerAuthState() || { status: 'required' };
    const st = String(info.status || 'required').toLowerCase();

    if (badge) {
      if (st === 'authorized') {
        badge.textContent = 'Owner Auth: Authorized';
        badge.className = 'tl-badge-sm border bg-emerald-500/10 text-emerald-400 border-emerald-500/30';
      } else if (st === 'invalid') {
        badge.textContent = 'Owner Auth: Invalid';
        badge.className = 'tl-badge-sm border bg-rose-500/10 text-rose-400 border-rose-500/30';
      } else if (st === 'expired') {
        badge.textContent = 'Owner Auth: Expired';
        badge.className = 'tl-badge-sm border bg-rose-500/10 text-rose-400 border-rose-500/30';
      } else if (st === 'remote_readonly') {
        badge.textContent = 'Remote Read-Only (No Owner Auth)';
        badge.className = 'tl-badge-sm border bg-slate-500/10 text-slate-400 border-slate-700';
      } else if (st === 'denied') {
        badge.textContent = 'Owner Auth: Denied';
        badge.className = 'tl-badge-sm border bg-rose-500/10 text-rose-400 border-rose-500/30';
      } else if (st === 'unavailable') {
        badge.textContent = 'Owner Auth: Unavailable';
        badge.className = 'tl-badge-sm border bg-amber-500/10 text-amber-400 border-amber-500/30';
      } else if (st === 'checking') {
        badge.textContent = 'Owner Auth: Checking...';
        badge.className = 'tl-badge-sm border bg-sky-500/10 text-sky-400 border-sky-500/30';
      } else {
        badge.textContent = 'Owner Auth: Required';
        badge.className = 'tl-badge-sm border bg-amber-500/10 text-amber-400 border-amber-500/30';
      }
    }
    if (detail) {
      if (info.message) {
        detail.textContent = info.message;
      } else if (st === 'authorized') {
        detail.textContent = 'Local TradeLens owner session is unlocked in memory. You may explicitly authenticate or disconnect configured brokers below.';
      } else if (st === 'invalid') {
        detail.textContent = 'The entered TradeLens Owner Secret did not match. Re-enter your local Owner Secret.';
      } else if (st === 'expired') {
        detail.textContent = 'Your authentication session expired. Re-unlock Owner Auth before authenticating brokers.';
      } else if (st === 'remote_readonly') {
        detail.textContent = 'Remote workstation sessions are strictly read-only and cannot authenticate or modify brokers.';
      } else if (st === 'denied') {
        detail.textContent = 'Access denied for Owner Auth operation.';
      } else if (st === 'unavailable') {
        detail.textContent = 'Backend unavailable while checking Owner Auth.';
      } else {
        detail.textContent = 'Unlock TradeLens Owner Auth before clicking Authenticate, Disconnect, or changing preferred providers.';
      }
    }
    if (unlockBtn) {
      const showUnlock = st !== 'authorized' && st !== 'remote_readonly';
      unlockBtn.classList.toggle('hidden', !showUnlock);
    }
    if (lockBtn) {
      const showLock = st === 'authorized';
      lockBtn.classList.toggle('hidden', !showLock);
    }
    if (state.lastSuccessPayload) {
      renderCards(state.lastSuccessPayload);
    }
  }

  function setButtonLoading(isLoading) {
    const btn = document.getElementById('brokersRefreshBtn');
    if (!btn) return;
    btn.disabled = isLoading;
    if (isLoading) {
      btn.innerHTML = '<span class="tl-spinner" aria-hidden="true"></span><span>Refreshing...</span>';
    } else {
      btn.innerHTML = '<i class="fa-solid fa-arrows-rotate" aria-hidden="true"></i><span>Refresh Status</span>';
    }
  }

  function renderBanner(message, isError = false, showRetry = false) {
    const banner = document.getElementById('brokersStatusBanner');
    if (!banner) return;
    if (!message) {
      banner.classList.add('hidden');
      banner.innerHTML = '';
      return;
    }
    banner.classList.remove('hidden');
    banner.className = isError
      ? 'rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-400 flex flex-wrap items-center justify-between gap-2'
      : 'rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-xs text-amber-400 flex flex-wrap items-center justify-between gap-2';
    banner.innerHTML = `
      <span>${escapeHtml(message)}</span>
      ${showRetry ? '<button type="button" id="brokersRetryBtn" class="px-2.5 py-1 rounded border border-theme sub-card-theme text-theme-primary font-semibold">Retry</button>' : ''}
    `;
    document.getElementById('brokersRetryBtn')?.addEventListener('click', () => loadBrokersStatus());
  }

  function renderMetaStrip(payload) {
    const tsEl = document.getElementById('brokersLastRefreshed');
    const execEl = document.getElementById('brokersOrderExecBadge');
    if (tsEl) {
      tsEl.textContent = state.lastRefreshedUtc
        ? `Last refreshed: ${formatTs(state.lastRefreshedUtc)}`
        : 'Not refreshed yet';
    }
    if (execEl && payload) {
      const disabled = payload.order_execution_enabled === false;
      execEl.textContent = disabled ? 'Order Execution: DISABLED (Read-Only)' : 'Order Execution: CHECK';
    }
    const readinessEl = document.getElementById('brokersCandleReadiness');
    if (readinessEl) {
      if (payload?.candle_readiness) {
        const summary = formatCandleReadinessSummary(payload.candle_readiness);
        readinessEl.textContent = `${summary.symbol || 'NSE'} ${summary.timeframe || ''}: ${summary.scannerReadiness} (${summary.availableCandleCount} candles, ${summary.dataFreshness}) — ${summary.explanation}`;
        readinessEl.hidden = false;
      } else {
        readinessEl.textContent = '';
        readinessEl.hidden = true;
      }
    }
  }

  function computeEligibilityFromProviders(payload) {
    if (payload && typeof payload.preference_eligibility === 'object' && payload.preference_eligibility) {
      return payload.preference_eligibility;
    }
    const providers = Array.isArray(payload?.providers) ? payload.providers : [];
    const fallback = {};
    PREFERRED_PURPOSES.forEach(({ key }) => {
      fallback[key] = {};
      providers.forEach((p) => {
        const pid = String(p?.provider_id || '');
        const caps = (p && typeof p.capabilities === 'object' && p.capabilities) ? p.capabilities : {};
        const capState = String(caps[key] || 'NOT_VERIFIED').toUpperCase();
        const connState = String(p?.connection_state || 'NOT_CONFIGURED').toUpperCase();
        const usable = capState === 'SUPPORTED' && p?.authenticated === true;
        fallback[key][pid] = {
          usable,
          capability_state: capState,
          connection_state: connState,
          reason: usable
            ? `${p?.display_name || pid} verified and usable.`
            : (capState !== 'SUPPORTED'
              ? `${p?.display_name || pid} capability is ${capState}.`
              : `${p?.display_name || pid} requires authentication (${connState}).`),
        };
      });
    });
    return fallback;
  }

  function readinessBadgeClass(stateCode) {
    const s = String(stateCode || 'NO_BROKER_SELECTED').toUpperCase();
    if (s === 'LIVE_DATA_READY') return 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30';
    if (s === 'HISTORICAL_ONLY' || s === 'WAITING_FOR_MARKET_SESSION' || s === 'WAITING_FOR_LIVE_FEED') {
      return 'bg-sky-500/10 text-sky-400 border-sky-500/30';
    }
    if (s === 'AUTHENTICATION_REQUIRED' || s === 'LIVE_DATA_STALE' || s === 'CAPABILITY_UNAVAILABLE') {
      return 'bg-amber-500/10 text-amber-400 border-amber-500/30';
    }
    return 'bg-slate-500/10 text-slate-400 border-slate-700';
  }

  function renderExplicitSelection(payload) {
    const sel = document.getElementById('brokersMarketDataSelect');
    const badge = document.getElementById('brokersReadinessBadge');
    const msgEl = document.getElementById('brokersReadinessMessage');
    const metaEl = document.getElementById('brokersReadinessMeta');
    const histEl = document.getElementById('brokersHistoricalFallbackLine');
    if (!sel && !badge && !msgEl) return;

    const providers = Array.isArray(payload?.providers) ? payload.providers : [];
    const routing = (payload && typeof payload.market_data_routing === 'object' && payload.market_data_routing)
      ? payload.market_data_routing
      : {};
    const st = (routing && typeof routing.status === 'object' && routing.status) ? routing.status : {};
    const selectedId = String(st.selected_broker || payload?.selected_broker || payload?.preferences?.market_data || '');
    const readinessCode = String(st.live_data_readiness || (selectedId ? 'LIVE_DATA_UNAVAILABLE' : 'NO_BROKER_SELECTED')).toUpperCase();
    const readinessDetail = st.live_data_readiness_detail || {};
    const hist = st.historical_fallback || {};

    if (sel) {
      sel.innerHTML = `<option value="" ${!selectedId ? 'selected' : ''}>No broker selected</option>`
        + providers.map((p) => {
          const pid = String(p?.provider_id || '');
          const label = String(p?.display_name || pid);
          const tag = p?.authenticated ? 'Authenticated' : 'Auth required';
          return `<option value="${escapeHtml(pid)}" ${selectedId === pid ? 'selected' : ''}>${escapeHtml(label)} (${tag})</option>`;
        }).join('');
    }
    if (badge) {
      badge.textContent = readinessCode;
      badge.className = `tl-badge-sm border font-mono ${readinessBadgeClass(readinessCode)}`;
    }
    if (msgEl) {
      msgEl.textContent = readinessDetail.plain_english || st.unavailable_reason || 'No broker selected. Choose a broker to configure your market-data source.';
    }
    if (metaEl) {
      const capMatrix = routing.capability_matrix || {};
      const selInfo = selectedId ? (capMatrix[selectedId] || {}) : {};
      const selCaps = selInfo.capabilities || {};
      const obsTs = st.latest_observation_timestamp ? formatTs(st.latest_observation_timestamp) : 'Unavailable';
      metaEl.innerHTML = [
        `<span><b>Selected:</b> ${escapeHtml(st.selected_broker_display || 'None selected')}</span>`,
        `<span><b>Auth:</b> ${st.authenticated ? 'AUTHENTICATED' : 'NOT AUTHENTICATED'}</span>`,
        `<span><b>Live Quotes:</b> ${escapeHtml(selCaps.live_quote || st.live_data_capability || 'UNAVAILABLE')}</span>`,
        `<span><b>Streaming:</b> ${escapeHtml(selCaps.websocket_streaming || 'UNAVAILABLE')}</span>`,
        `<span><b>Historical Candles:</b> ${escapeHtml(selCaps.historical_daily_candles || 'UNAVAILABLE')}</span>`,
        `<span><b>Market Session:</b> ${escapeHtml(st.market_session || 'UNKNOWN')}</span>`,
        `<span><b>Latest Obs:</b> ${escapeHtml(obsTs)}</span>`,
      ].join(' · ');
    }
    if (histEl) {
      const hSrc = hist.source || 'PUBLIC_NSE_EOD';
      const hArch = hist.archive_source || '--';
      const hDate = hist.exchange_session_date || '--';
      histEl.textContent = `Historical fallback: ${hSrc} (${hArch} · ${hDate}) — never labelled LIVE.`;
    }
  }

  function renderSymbolCoverage(covPayload) {
    const sumEl = document.getElementById('brokersSymbolCoverageSummary');
    const bodyEl = document.getElementById('brokersSymbolCoverageBody');
    if (!sumEl && !bodyEl) return;
    if (!covPayload || typeof covPayload !== 'object') {
      if (sumEl) sumEl.textContent = 'Coverage unavailable.';
      return;
    }
    const s = covPayload.summary || {};
    if (sumEl) {
      sumEl.textContent = `Fresh Live: ${s.live_ready ?? 0} · Waiting/Unsubscribed: ${s.waiting ?? 0} · Unsupported: ${s.unsupported ?? 0} · Auth Needed: ${s.auth_required ?? 0} · Stale/Unavailable: ${s.stale_or_unavailable ?? 0}`;
    }
    if (bodyEl) {
      const rows = Array.isArray(covPayload.symbols) ? covPayload.symbols : [];
      bodyEl.innerHTML = rows.length
        ? rows.map((r) => {
            const subLife = String(r.subscription_lifecycle_state || r.subscription_status || 'NOT_REQUESTED');
            const canUnsub = r.user_requested === true;
            return `
            <tr class="border-t border-theme">
              <td class="py-1.5 pr-2 font-mono font-semibold text-theme-primary">${escapeHtml(r.symbol)}</td>
              <td class="py-1.5 px-2 font-mono text-[10px]">${escapeHtml(r.coverage_state)}</td>
              <td class="py-1.5 px-2 font-mono text-[10px] text-theme-secondary">${escapeHtml(r.last_observation_timestamp ? formatTs(r.last_observation_timestamp) : '--')}</td>
              <td class="py-1.5 px-2 text-[11px] text-theme-secondary">${escapeHtml(r.unavailable_reason || (r.live_ready ? 'Fresh live tick' : '--'))}</td>
              <td class="py-1.5 pl-2 text-right font-mono text-[10px] space-x-1">
                <span class="text-theme-secondary">${escapeHtml(subLife)}</span>
                ${canUnsub ? `<button type="button" data-unsub-symbol="${escapeHtml(r.symbol)}" class="px-1.5 py-0.5 rounded border border-rose-500/40 text-rose-400 hover:bg-rose-500/10">Unsubscribe</button>` : ''}
              </td>
            </tr>
          `;
          }).join('')
        : '<tr><td colspan="5" class="py-2 text-theme-secondary">No symbols requested.</td></tr>';
    }
  }

  async function handleSubscribeSymbols() {
    if (state.actionBusy) return;
    const inp = document.getElementById('brokersSubSymbolInput');
    const fb = document.getElementById('brokersSubFeedback');
    const raw = (inp?.value || '').trim();
    const symbols = raw.split(',').map((s) => s.trim().toUpperCase()).filter(Boolean);
    if (!symbols.length) {
      if (fb) fb.textContent = 'Enter at least one NSE symbol (e.g. TCS, INFY) before clicking Subscribe.';
      return;
    }
    state.actionBusy = true;
    try {
      const res = await apiFetch('/api/brokers/subscriptions', {
        method: 'POST',
        ownerAuth: true,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbols, exchange: 'NSE' }),
      });
      const body = await res.json().catch(() => ({}));
      if (res.status === 401 || body.reason_code === 'OWNER_AUTH_REQUIRED') {
        const msg = 'Unlock TradeLens Owner Auth before requesting live symbol subscriptions.';
        if (fb) fb.textContent = msg;
        if (onOwnerAuthRequired) onOwnerAuthRequired(body);
        return;
      }
      if (!res.ok) {
        if (fb) fb.textContent = body.error || `Subscription request rejected (HTTP ${res.status}).`;
        return;
      }
      const results = Array.isArray(body.results) ? body.results : [];
      const summaryTxt = results.map((r) => `${r.symbol}: ${r.state}${r.reason ? ` (${r.reason})` : ''}`).join(' · ');
      if (fb) fb.textContent = summaryTxt || body.reason || 'Subscription request processed.';
      if (body.ok && inp) inp.value = '';
      await loadSymbolCoverage();
    } catch (err) {
      if (fb) fb.textContent = err?.message || 'Unable to request symbol subscriptions.';
    } finally {
      state.actionBusy = false;
    }
  }

  async function handleUnsubscribeSymbol(symbol) {
    if (!symbol || state.actionBusy) return;
    const fb = document.getElementById('brokersSubFeedback');
    state.actionBusy = true;
    try {
      const res = await apiFetch('/api/brokers/subscriptions/unsubscribe', {
        method: 'POST',
        ownerAuth: true,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbols: [symbol], exchange: 'NSE' }),
      });
      const body = await res.json().catch(() => ({}));
      if (res.status === 401 || body.reason_code === 'OWNER_AUTH_REQUIRED') {
        if (fb) fb.textContent = 'Unlock TradeLens Owner Auth before unsubscribing symbols.';
        if (onOwnerAuthRequired) onOwnerAuthRequired(body);
        return;
      }
      if (fb) fb.textContent = res.ok ? `Unsubscribed ${symbol}.` : (body.error || `Unsubscribe failed (HTTP ${res.status}).`);
      await loadSymbolCoverage();
    } catch (err) {
      if (fb) fb.textContent = err?.message || 'Unable to unsubscribe symbol.';
    } finally {
      state.actionBusy = false;
    }
  }

  document.getElementById('brokersSubscribeBtn')?.addEventListener('click', handleSubscribeSymbols);
  document.getElementById('brokersSymbolCoverageBody')?.addEventListener('click', (ev) => {
    const btn = ev.target?.closest?.('[data-unsub-symbol]');
    if (btn) {
      handleUnsubscribeSymbol(btn.getAttribute('data-unsub-symbol'));
    }
  });

  function renderCoverageError(errorMessage, { expectedBroker = undefined } = {}) {
    const sumEl = document.getElementById('brokersSymbolCoverageSummary');
    const bodyEl = document.getElementById('brokersSymbolCoverageBody');
    const hasMatchingPrior = Boolean(
      state.lastCoveragePayload
      && (expectedBroker === undefined || state.lastCoverageBroker === (expectedBroker || null))
    );
    if (hasMatchingPrior) {
      if (sumEl) {
        const s = state.lastCoveragePayload.summary || {};
        sumEl.textContent = `STALE (${errorMessage}) · Fresh Live: ${s.live_ready ?? 0} · Stale/Unavailable: ${s.stale_or_unavailable ?? 0}`;
      }
      return;
    }
    if (sumEl) {
      sumEl.textContent = `Coverage refresh failed (${errorMessage}).`;
    }
    if (bodyEl) {
      bodyEl.innerHTML = `<tr><td colspan="5" class="py-2 text-rose-400">Unable to refresh symbol coverage (${escapeHtml(errorMessage)}). Confirmed broker selection is preserved; click Refresh Status to retry.</td></tr>`;
    }
  }

  async function loadSymbolCoverage(opts = {}) {
    const expectedBroker = Object.prototype.hasOwnProperty.call(opts, 'expectedBroker') ? opts.expectedBroker : undefined;
    const covReqId = ++state.coverageRequestSeq;
    try {
      const res = await apiFetch('/api/brokers/symbol-coverage');
      if (covReqId !== state.coverageRequestSeq) return;
      if (!res.ok) {
        renderCoverageError(`HTTP ${res.status}`, { expectedBroker });
        return;
      }
      const cov = await res.json();
      if (covReqId !== state.coverageRequestSeq) return;
      state.lastCoveragePayload = cov;
      state.lastCoverageBroker = cov?.selected_broker ?? null;
      renderSymbolCoverage(cov);
    } catch (err) {
      if (covReqId !== state.coverageRequestSeq) return;
      renderCoverageError(err?.message || 'NETWORK_ERROR', { expectedBroker });
    }
  }

  function renderPreferences(payload) {
    const grid = document.getElementById('brokersPreferencesGrid');
    const statusLine = document.getElementById('brokersPreferencesFeedback');
    if (!grid) return;

    const providers = Array.isArray(payload?.providers) ? payload.providers : [];
    const preferences = (payload && typeof payload.preferences === 'object' && payload.preferences) ? payload.preferences : {};
    const eligibility = computeEligibilityFromProviders(payload);

    grid.innerHTML = PREFERRED_PURPOSES.map(({ key, label }) => {
      const selected = preferences[key] || '';
      const purposeElig = eligibility[key] || {};
      const eligibleCount = providers.filter((p) => purposeElig[String(p?.provider_id || '')]?.usable).length;
      const disabledReasons = providers
        .filter((p) => !purposeElig[String(p?.provider_id || '')]?.usable)
        .map((p) => {
          const pid = String(p?.provider_id || '');
          const info = purposeElig[pid] || {};
          return `${p?.display_name || pid}: ${info.capability_state !== 'SUPPORTED' ? info.capability_state : info.connection_state}`;
        });

      return `
        <div class="sub-card-theme border border-theme rounded-lg p-3 space-y-2">
          <div class="flex items-center justify-between gap-2">
            <label for="prefSelect-${escapeHtml(key)}" class="text-xs font-semibold text-theme-primary">${escapeHtml(label)}</label>
            <span class="tl-badge-sm border ${eligibleCount > 0 ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/30' : 'bg-slate-500/10 text-slate-400 border-slate-700'}">
              ${eligibleCount > 0 ? `${eligibleCount} usable` : 'None usable'}
            </span>
          </div>
          <select id="prefSelect-${escapeHtml(key)}" data-pref-purpose="${escapeHtml(key)}"
            class="w-full px-2.5 py-1.5 rounded border border-theme sub-card-theme text-xs text-theme-primary font-mono">
            <option value="" ${!selected ? 'selected' : ''}>None selected</option>
            ${providers.map((p) => {
              const pid = String(p?.provider_id || '');
              const entry = purposeElig[pid] || {};
              const usable = entry.usable === true;
              const isSel = selected === pid;
              const suffix = usable
                ? 'USABLE'
                : (entry.capability_state !== 'SUPPORTED' ? entry.capability_state : `${entry.connection_state} - connect first`);
              return `<option value="${escapeHtml(pid)}" ${isSel ? 'selected' : ''} ${(!usable && !isSel) ? 'disabled' : ''}>${escapeHtml(p?.display_name || pid)} (${escapeHtml(suffix)})</option>`;
            }).join('')}
          </select>
          <p class="text-[11px] text-theme-secondary leading-snug">
            ${disabledReasons.length ? escapeHtml(`Unavailable: ${disabledReasons.join(' · ')}`) : 'All listed providers verified for this purpose.'}
          </p>
        </div>
      `;
    }).join('');

    if (statusLine && !statusLine.textContent) {
      statusLine.textContent = 'Select providers independently per capability. Unverified or disconnected providers cannot be activated.';
    }

    grid.querySelectorAll('select[data-pref-purpose]').forEach((sel) => {
      sel.addEventListener('change', () => handlePreferenceChange(sel.getAttribute('data-pref-purpose'), sel.value));
    });
  }

  async function handlePreferenceChange(purpose, providerId) {
    if (!purpose) return;
    const prefReqId = ++state.preferenceRequestSeq;
    const statusLine = document.getElementById('brokersPreferencesFeedback');
    const msgEl = document.getElementById('brokersReadinessMessage');
    try {
      const res = await apiFetch('/api/brokers/preferences', {
        method: 'POST',
        ownerAuth: true,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ purpose, provider_id: providerId || null }),
      });
      if (prefReqId !== state.preferenceRequestSeq) return;
      const body = await res.json().catch(() => ({}));
      if (prefReqId !== state.preferenceRequestSeq) return;
      if (res.status === 401 || body.reason_code === 'OWNER_AUTH_REQUIRED') {
        const msg = 'TradeLens Owner Authentication is required to change preferred providers. Unlock Owner Auth above (separate from Angel One credentials and Remote Workstation Session Auth).';
        renderBanner(msg, true, false);
        if (statusLine) statusLine.textContent = msg;
        if (onOwnerAuthRequired) onOwnerAuthRequired(body);
        renderOwnerAuthSummary({ status: 'expired', message: msg });
        if (state.lastSuccessPayload) {
          renderExplicitSelection(state.lastSuccessPayload);
          renderPreferences(state.lastSuccessPayload);
        }
        return;
      }
      if (res.status === 404 || res.status === 501) {
        renderBanner('Running backend does not expose /api/brokers/preferences yet. Approve a controlled backend restart to persist preferred providers.', false, true);
        if (state.lastSuccessPayload) {
          renderExplicitSelection(state.lastSuccessPayload);
          renderPreferences(state.lastSuccessPayload);
        }
        return;
      }
      if (!res.ok) {
        const msg = body.error || `Preference update rejected (HTTP ${res.status}).`;
        renderBanner(msg, true, false);
        if (statusLine) statusLine.textContent = msg;
        if (msgEl && purpose === 'market_data') msgEl.textContent = msg;
        if (state.lastSuccessPayload) {
          renderExplicitSelection(state.lastSuccessPayload);
          renderPreferences(state.lastSuccessPayload);
        }
        return;
      }
      state.lastSuccessPayload = body;
      state.lastRefreshedUtc = body.evaluated_at_utc || new Date().toISOString();
      renderBanner('');
      renderMetaStrip(body);
      renderExplicitSelection(body);
      renderCards(body);
      renderPreferences(body);
      if (statusLine) {
        statusLine.textContent = providerId
          ? `Saved preferred provider '${providerId}' for ${purpose}.`
          : `Cleared preferred provider for ${purpose}.`;
      }
      if (purpose === 'market_data') {
        const confirmedBroker = body?.market_data_routing?.status?.selected_broker ?? body?.preferences?.market_data ?? (providerId || null);
        await loadSymbolCoverage({ expectedBroker: confirmedBroker });
      }
    } catch (err) {
      if (prefReqId !== state.preferenceRequestSeq) return;
      renderBanner(err?.message || 'Unable to save broker preference.', true, false);
      if (state.lastSuccessPayload) {
        renderExplicitSelection(state.lastSuccessPayload);
        renderPreferences(state.lastSuccessPayload);
      }
    }
  }

  async function handleProviderAction(providerId, actionKind, btnEl) {
    if (!providerId || !actionKind || state.actionBusy) return;

    let endpoint = null;
    const payload = {};
    if (providerId === 'angel_one' && actionKind === 'connect') {
      endpoint = '/api/broker/authenticate';
    } else if (providerId === 'angel_one' && actionKind === 'disconnect') {
      endpoint = '/api/broker/logout';
    } else if (providerId === 'groww' && actionKind === 'connect') {
      endpoint = '/api/brokers/groww/authenticate';
    } else if (providerId === 'groww' && actionKind === 'disconnect') {
      endpoint = '/api/brokers/groww/logout';
    } else if (providerId === 'zerodha' && actionKind === 'disconnect') {
      endpoint = '/api/brokers/zerodha/logout';
      payload.revoke_broker_session = false;
    } else {
      renderBanner(`Explicit ${actionKind} action is unavailable for ${providerId}.`, true, false);
      return;
    }

    state.actionBusy = true;
    const origText = btnEl ? btnEl.textContent : '';
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = actionKind === 'connect' ? 'Authenticating...' : 'Disconnecting...';
    }
    try {
      const res = await apiFetch(endpoint, {
        method: 'POST',
        ownerAuth: true,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const body = await res.json().catch(() => ({}));
      if (res.status === 401 || body.reason_code === 'OWNER_AUTH_REQUIRED') {
        const msg = 'TradeLens Owner Authentication is required for broker connect/disconnect actions. Unlock Owner Auth above (this is your local TradeLens owner secret, separate from Angel One .env credentials and Remote Workstation Session Auth).';
        renderBanner(msg, true, false);
        if (onOwnerAuthRequired) onOwnerAuthRequired(body);
        renderOwnerAuthSummary({ status: 'expired', message: msg });
      } else if (!res.ok) {
        const msg =
          body.reason ||
          body.error ||
          (Array.isArray(body.failure_reasons) && body.failure_reasons[0]) ||
          body?.signals?.broker_auth_detail ||
          `${providerId} ${actionKind} failed (HTTP ${res.status}).`;
        renderBanner(msg, true, false);
      } else {
        const okMsg =
          body.reason ||
          body?.signals?.broker_auth_detail ||
          (actionKind === 'connect'
            ? `${providerId} authenticated via explicit user action.`
            : `${providerId} disconnected cleanly (unrelated sessions untouched).`);
        renderBanner(okMsg, false, false);
        if (onBrokerAuthChanged) onBrokerAuthChanged(providerId, actionKind, body);
      }
      await loadBrokersStatus();
    } catch (err) {
      renderBanner(err?.message || `${providerId} ${actionKind} request failed.`, true, false);
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = origText;
      }
    } finally {
      state.actionBusy = false;
    }
  }

  function renderCards(payload) {
    const grid = document.getElementById('brokersCardsGrid');
    if (!grid) return;
    const providers = Array.isArray(payload?.providers) ? payload.providers : [];
    if (providers.length === 0) {
      grid.innerHTML = `
        <div class="col-span-full sub-card-theme border border-theme rounded-xl p-5 text-xs text-theme-secondary">
          No broker provider status entries returned by backend.
        </div>
      `;
      return;
    }

    grid.innerHTML = providers.map((p) => {
      const pid = String(p?.provider_id || 'unknown');
      const displayName = String(p?.display_name || pid);
      const authBadge = deriveAuthBadge(p);
      const dataBadge = deriveDataBadge(p);
      const portfolioBadge = derivePortfolioBadge(p);
      const diag = (p && typeof p.diagnostics === 'object' && p.diagnostics) ? p.diagnostics : {};
      const freshness = String(diag.freshness_status || 'UNAVAILABLE').toUpperCase();
      const freshCls = freshnessBadgeClass(freshness);
      const lastAuthTs = formatAuthTs(p?.last_authenticated_at);
      const lastTs = formatTs(p?.last_known_data_timestamp);
      const caps = (p && typeof p.capabilities === 'object' && p.capabilities) ? p.capabilities : {};
      const coreKeys = new Set(CORE_CAPABILITY_ROWS.map(([k]) => k));
      const extraCaps = Object.entries(caps).filter(([k]) => !coreKeys.has(k));
      const hasWsInfo = Object.prototype.hasOwnProperty.call(diag, 'ws_running');
      const ownerInfo = getOwnerAuthState() || { status: 'required' };
      const ownerStatus = String(ownerInfo.status || 'required').toLowerCase();
      const act = deriveProviderActionState(p);
      const ownerLocked = ownerStatus !== 'authorized';
      const connectEnabled = act.canConnect && !ownerLocked;
      const disconnectEnabled = act.canDisconnect && !ownerLocked;
      const ownerLockNote = ownerStatus === 'remote_readonly'
        ? 'Remote session is read-only; broker connect/disconnect is restricted to the local Home Mac owner.'
        : 'Unlock TradeLens Owner Auth above to enable this action.';
      const connectTitle = act.canConnect && ownerLocked ? ownerLockNote : act.connectReason;
      const disconnectTitle = act.canDisconnect && ownerLocked ? ownerLockNote : act.disconnectReason;

      return `
        <article class="card-theme border border-theme rounded-xl p-4 space-y-3 min-w-0 flex flex-col justify-between" data-provider-id="${escapeHtml(pid)}">
          <div class="space-y-3">
            <div class="flex flex-wrap items-start justify-between gap-2">
              <div class="min-w-0">
                <h3 class="text-sm font-bold text-theme-primary">${escapeHtml(displayName)}</h3>
                <p class="text-[11px] font-mono text-theme-secondary">${escapeHtml(pid)}</p>
              </div>
              <span class="tl-badge-sm border border-theme sub-card-theme text-theme-secondary">READ-ONLY</span>
            </div>

            <div class="grid grid-cols-2 gap-2 text-xs">
              <div class="sub-card-theme border border-theme rounded-lg p-2.5 space-y-1 min-w-0">
                <div class="text-[10px] uppercase tracking-wider text-theme-secondary font-semibold">Authentication</div>
                <span class="tl-badge-sm inline-block max-w-full break-all leading-tight border ${authBadge.cls}">${escapeHtml(authBadge.label)}</span>
              </div>
              <div class="sub-card-theme border border-theme rounded-lg p-2.5 space-y-1 min-w-0">
                <div class="text-[10px] uppercase tracking-wider text-theme-secondary font-semibold">Data Connection</div>
                <span class="tl-badge-sm inline-block max-w-full break-all leading-tight border ${dataBadge.cls}">${escapeHtml(dataBadge.label)}</span>
              </div>
            </div>

            <div class="sub-card-theme border border-theme rounded-lg p-2.5 space-y-1.5 text-xs">
              <div class="flex flex-wrap items-center justify-between gap-1">
                <span class="text-theme-secondary">Last Successful Auth</span>
                <span class="font-mono text-[11px] text-theme-primary">${escapeHtml(lastAuthTs)}</span>
              </div>
              <div class="flex flex-wrap items-center justify-between gap-1">
                <span class="text-theme-secondary">Last Data Time</span>
                <span class="font-mono text-[11px] text-theme-primary">${escapeHtml(lastTs)}</span>
              </div>
              <div class="flex flex-wrap items-center justify-between gap-1">
                <span class="text-theme-secondary">Portfolio API</span>
                <span class="tl-badge-sm border ${portfolioBadge.cls}">${escapeHtml(portfolioBadge.label)}</span>
              </div>
              <div class="flex flex-wrap items-center justify-between gap-1">
                <span class="text-theme-secondary">Data Freshness</span>
                <span class="tl-badge-sm border ${freshCls}">${escapeHtml(freshness)}</span>
              </div>
              ${hasWsInfo ? `
                <div class="flex flex-wrap items-center justify-between gap-1 pt-1 border-t border-theme">
                  <span class="text-theme-secondary">WebSocket Feed</span>
                  <span class="font-mono text-[11px] text-theme-primary">${diag.ws_running ? 'RUNNING' : 'STOPPED'} · ticks=${escapeHtml(diag.valid_tick_count ?? 0)} · subs=${escapeHtml(diag.subscribed_instrument_count ?? 0)}</span>
                </div>
              ` : ''}
            </div>

            <div class="space-y-1.5">
              <div class="text-[10px] uppercase tracking-wider text-theme-secondary font-semibold">Core Capabilities</div>
              <div class="space-y-1">
                ${CORE_CAPABILITY_ROWS.map(([capKey, capLabel]) => {
                  const capState = caps[capKey] || 'NOT_VERIFIED';
                  return `
                    <div class="flex items-center justify-between gap-2 text-[11px]">
                      <span class="text-theme-primary font-medium truncate">${escapeHtml(capLabel)}</span>
                      <span class="tl-badge-sm border shrink-0 ${capabilityBadgeClass(capState)}">${escapeHtml(String(capState).toUpperCase())}</span>
                    </div>
                  `;
                }).join('')}
              </div>
            </div>

            <details class="sub-card-theme border border-theme rounded-lg px-2.5 py-1.5 text-[11px]">
              <summary class="cursor-pointer font-semibold text-theme-secondary">All Declared Capabilities (${extraCaps.length + CORE_CAPABILITY_ROWS.length})</summary>
              <div class="space-y-1 pt-2 mt-1.5 border-t border-theme">
                ${extraCaps.map(([capName, capState]) => `
                  <div class="flex items-center justify-between gap-2 text-[11px]">
                    <span class="font-mono text-theme-secondary truncate">${escapeHtml(capName)}</span>
                    <span class="tl-badge-sm border shrink-0 ${capabilityBadgeClass(capState)}">${escapeHtml(String(capState).toUpperCase())}</span>
                  </div>
                `).join('')}
              </div>
            </details>

            <div class="rounded-lg border border-theme sub-card-theme p-2.5 space-y-1 text-[11px]">
              <div class="font-semibold text-theme-primary">${escapeHtml(formatProviderReason(p, getOwnerAuthState()))}</div>
              ${act.limitations.map((lim) => `<div class="text-theme-secondary">• ${escapeHtml(lim)}</div>`).join('')}
            </div>
          </div>

          <div class="border-t border-theme pt-3 space-y-1.5">
            <div class="flex flex-wrap items-center gap-2">
              <button type="button"
                data-broker-provider="${escapeHtml(pid)}"
                data-broker-action="connect"
                ${connectEnabled ? '' : 'disabled'}
                title="${escapeHtml(connectTitle)}"
                class="px-3 py-1.5 rounded border text-xs font-semibold ${connectEnabled ? 'bg-emerald-600 hover:bg-emerald-500 border-emerald-500/40 text-white' : 'sub-card-theme border-theme text-theme-secondary opacity-60 cursor-not-allowed'}">
                ${escapeHtml(act.connectLabel)}
              </button>
              <button type="button"
                data-broker-provider="${escapeHtml(pid)}"
                data-broker-action="disconnect"
                ${disconnectEnabled ? '' : 'disabled'}
                title="${escapeHtml(disconnectTitle)}"
                class="px-3 py-1.5 rounded border text-xs font-semibold ${disconnectEnabled ? 'sub-card-theme border-rose-500/40 text-rose-400 hover:bg-rose-500/10' : 'sub-card-theme border-theme text-theme-secondary opacity-60 cursor-not-allowed'}">
                ${escapeHtml(act.disconnectLabel)}
              </button>
            </div>
            ${ownerLocked && (act.canConnect || act.canDisconnect)
              ? `<p class="text-[11px] text-amber-400">${escapeHtml(ownerLockNote)}</p>`
              : (!act.canConnect && !act.canDisconnect ? `<p class="text-[11px] text-theme-secondary">${escapeHtml(act.connectReason)}</p>` : '')}
          </div>
        </article>
      `;
    }).join('');

    grid.querySelectorAll('button[data-broker-action]').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (btn.disabled) return;
        handleProviderAction(btn.getAttribute('data-broker-provider'), btn.getAttribute('data-broker-action'), btn);
      });
    });
  }

  function renderLoadingSkeleton() {
    const grid = document.getElementById('brokersCardsGrid');
    if (!grid) return;
    grid.innerHTML = [1, 2, 3].map(() => `
      <div class="card-theme border border-theme rounded-xl p-4 space-y-3" aria-busy="true">
        <span class="tl-skeleton" style="width: 55%; height: 1rem;"></span>
        <span class="tl-skeleton" style="width: 100%; height: 2.5rem;"></span>
        <span class="tl-skeleton" style="width: 100%; height: 4rem;"></span>
      </div>
    `).join('');
  }

  async function loadBrokersStatus() {
    const reqId = ++state.requestSeq;
    state.loading = true;
    setButtonLoading(true);
    if (!state.lastSuccessPayload) {
      renderLoadingSkeleton();
    }

    try {
      const res = await apiFetch('/api/brokers/status');
      if (reqId !== state.requestSeq) return;

      if (res.status === 404 || res.status === 501) {
        const msg = 'The running backend does not expose /api/brokers/status yet. Approve a controlled backend restart to activate the Multi-Broker Status endpoint.';
        state.lastError = msg;
        renderBanner(msg, false, true);
        if (!state.lastSuccessPayload) {
          const grid = document.getElementById('brokersCardsGrid');
          if (grid) {
            grid.innerHTML = `<div class="col-span-full sub-card-theme border border-theme rounded-xl p-5 text-xs text-theme-secondary">${escapeHtml(msg)}</div>`;
          }
        }
        return;
      }

      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        const msg = errBody.error || `Unable to load broker status (HTTP ${res.status}).`;
        state.lastError = msg;
        renderBanner(
          state.lastSuccessPayload ? `${msg} Showing last verified status.` : msg,
          true,
          true
        );
        return;
      }

      const payload = await res.json();
      if (reqId !== state.requestSeq) return;
      state.lastSuccessPayload = payload;
      state.lastRefreshedUtc = payload.evaluated_at_utc || new Date().toISOString();
      state.lastError = null;
      renderBanner('');
      renderMetaStrip(payload);
      renderExplicitSelection(payload);
      renderCards(payload);
      renderPreferences(payload);
      loadSymbolCoverage();
    } catch (err) {
      if (reqId !== state.requestSeq) return;
      const msg = err?.message || 'Unable to reach TradeLens backend for broker status.';
      state.lastError = msg;
      renderBanner(
        state.lastSuccessPayload ? `${msg} Showing last verified status.` : msg,
        true,
        true
      );
      if (!state.lastSuccessPayload) {
        const grid = document.getElementById('brokersCardsGrid');
        if (grid) {
          grid.innerHTML = `<div class="col-span-full sub-card-theme border border-theme rounded-xl p-5 text-xs text-rose-400">${escapeHtml(msg)}</div>`;
        }
      }
    } finally {
      if (reqId === state.requestSeq) {
        state.loading = false;
        setButtonLoading(false);
      }
    }
  }

  return {
    state,
    loadBrokersStatus,
    handlePreferenceChange,
    renderExplicitSelection,
    renderSymbolCoverage,
    loadSymbolCoverage,
    renderCards,
    renderPreferences,
    renderOwnerAuthSummary,
    deriveAuthBadge,
    deriveDataBadge,
    deriveProviderActionState,
  };
}
