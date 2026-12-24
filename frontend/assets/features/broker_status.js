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
  if (conn === 'DISCONNECTED') {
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

export function createBrokerStatusController() {
  const state = {
    requestSeq: 0,
    loading: false,
    lastSuccessPayload: null,
    lastRefreshedUtc: null,
    lastError: null,
  };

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
      const lastTs = formatTs(p?.last_known_data_timestamp);
      const caps = (p && typeof p.capabilities === 'object' && p.capabilities) ? Object.entries(p.capabilities) : [];
      const hasWsInfo = Object.prototype.hasOwnProperty.call(diag, 'ws_running');
      const showGrowwActions = pid === 'groww' && (diag.ready_for_authentication === true || diag.auth_expired === true || p?.authenticated === true);

      return `
        <article class="card-theme border border-theme rounded-xl p-4 space-y-3 min-w-0" data-provider-id="${escapeHtml(pid)}">
          <div class="flex flex-wrap items-start justify-between gap-2">
            <div class="min-w-0">
              <h3 class="text-sm font-bold text-theme-primary">${escapeHtml(displayName)}</h3>
              <p class="text-[11px] font-mono text-theme-secondary">${escapeHtml(pid)}</p>
            </div>
            <span class="tl-badge-sm border border-theme sub-card-theme text-theme-secondary">READ-ONLY</span>
          </div>

          <div class="grid grid-cols-2 gap-2 text-xs">
            <div class="sub-card-theme border border-theme rounded-lg p-2.5 space-y-1">
              <div class="text-[10px] uppercase tracking-wider text-theme-secondary font-semibold">Authentication</div>
              <span class="tl-badge-sm border ${authBadge.cls}">${escapeHtml(authBadge.label)}</span>
            </div>
            <div class="sub-card-theme border border-theme rounded-lg p-2.5 space-y-1">
              <div class="text-[10px] uppercase tracking-wider text-theme-secondary font-semibold">Data Connection</div>
              <span class="tl-badge-sm border ${dataBadge.cls}">${escapeHtml(dataBadge.label)}</span>
            </div>
          </div>

          <div class="sub-card-theme border border-theme rounded-lg p-2.5 space-y-1.5 text-xs">
            <div class="flex flex-wrap items-center justify-between gap-1">
              <span class="text-theme-secondary">Portfolio API</span>
              <span class="tl-badge-sm border ${portfolioBadge.cls}">${escapeHtml(portfolioBadge.label)}</span>
            </div>
            <div class="flex flex-wrap items-center justify-between gap-1">
              <span class="text-theme-secondary">Data Freshness</span>
              <span class="tl-badge-sm border ${freshCls}">${escapeHtml(freshness)}</span>
            </div>
            <div class="flex flex-wrap items-center justify-between gap-1">
              <span class="text-theme-secondary">Last Data Time</span>
              <span class="font-mono text-[11px] text-theme-primary">${escapeHtml(lastTs)}</span>
            </div>
            ${hasWsInfo ? `
              <div class="flex flex-wrap items-center justify-between gap-1 pt-1 border-t border-theme">
                <span class="text-theme-secondary">WebSocket Feed</span>
                <span class="font-mono text-[11px] text-theme-primary">${diag.ws_running ? 'RUNNING' : 'STOPPED'} · ticks=${escapeHtml(diag.valid_tick_count ?? 0)} · subs=${escapeHtml(diag.subscribed_instrument_count ?? 0)}</span>
              </div>
            ` : ''}
          </div>

          <div class="space-y-1.5">
            <div class="text-[10px] uppercase tracking-wider text-theme-secondary font-semibold">Declared Capabilities</div>
            <div class="space-y-1">
              ${caps.map(([capName, capState]) => `
                <div class="flex items-center justify-between gap-2 text-[11px]">
                  <span class="font-mono text-theme-secondary truncate">${escapeHtml(capName)}</span>
                  <span class="tl-badge-sm border shrink-0 ${capabilityBadgeClass(capState)}">${escapeHtml(String(capState).toUpperCase())}</span>
                </div>
              `).join('')}
            </div>
          </div>

          <div class="text-[11px] text-theme-secondary border-t border-theme pt-2 flex flex-wrap items-center justify-between gap-2">
            <span>${escapeHtml(p?.reason || 'Status reported by backend.')}</span>
            ${showGrowwActions ? (
              p?.authenticated === true
                ? '<button type="button" data-groww-action="logout" class="px-2.5 py-1 rounded border border-theme sub-card-theme text-theme-primary font-semibold shrink-0">Logout Local Session</button>'
                : '<button type="button" data-groww-action="authenticate" class="px-2.5 py-1 rounded border border-sky-500/40 bg-sky-500/10 text-sky-400 font-semibold shrink-0">Authenticate Groww</button>'
            ) : ''}
          </div>
        </article>
      `;
    }).join('');

    grid.querySelectorAll('[data-groww-action]').forEach((btn) => {
      btn.addEventListener('click', () => handleGrowwAction(btn.getAttribute('data-groww-action'), btn));
    });
  }

  async function handleGrowwAction(action, btnEl) {
    if (!action || state.loading) return;
    const isAuth = action === 'authenticate';
    const endpoint = isAuth ? '/api/brokers/groww/authenticate' : '/api/brokers/groww/logout';
    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = isAuth ? 'Authenticating...' : 'Logging out...';
    }
    try {
      const res = await apiFetch(endpoint, { method: 'POST', body: JSON.stringify({}) });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        renderBanner(body.reason || body.error || `Groww ${action} failed (HTTP ${res.status}).`, true, false);
      } else {
        renderBanner(body.reason || (isAuth ? 'Groww authenticated in memory.' : 'Local Groww session cleared.'), false, false);
      }
      await loadBrokersStatus();
    } catch (err) {
      renderBanner(err?.message || `Groww ${action} request failed.`, true, false);
      if (btnEl) {
        btnEl.disabled = false;
        btnEl.textContent = isAuth ? 'Authenticate Groww' : 'Logout Local Session';
      }
    }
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
      renderCards(payload);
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
    renderCards,
    deriveAuthBadge,
    deriveDataBadge,
  };
}
