import { useEffect, useMemo, useState } from 'react';
import {
  ErrorState,
  FilterBar,
  LoadingState,
  SearchInput,
} from '../../../components/shared';
import { Button, Card, Select } from '../../../components/ui';
import { useAppStore } from '../../../stores/useAppStore';
import { useBrokerSelection } from '../hooks/useBrokerSelection';
import { useSymbolCoverage } from '../hooks/useSymbolCoverage';
import { SymbolCoverageTable } from './SymbolCoverageTable';
import { SymbolSubscriptionForm } from './SymbolSubscriptionForm';

type CoverageFilter =
  | 'ALL'
  | 'LIVE_READY'
  | 'WAITING'
  | 'STALE_OR_UNAVAILABLE'
  | 'AUTH_REQUIRED'
  | 'UNSUPPORTED';

type CoverageSort = 'SYMBOL_ASC' | 'SYMBOL_DESC' | 'STATE' | 'LAST_TICK_DESC';

export function SymbolCoveragePanel() {
  const {
    coveragePayload,
    coverageState,
    coverageError,
    coverageStale,
    subscriptionError,
    subscriptionFeedback,
    subscriptionBusy,
    fetchSymbolCoverage,
    requestSymbolSubscriptions,
    unsubscribeSymbol,
  } = useSymbolCoverage();
  const { selectedBroker } = useBrokerSelection();
  const ownerAuthStatus = useAppStore((s) => s.ownerAuthStatus);
  const ownerAuthorized = ownerAuthStatus === 'authorized';

  const [searchTerm, setSearchTerm] = useState('');
  const [stateFilter, setStateFilter] = useState<CoverageFilter>('ALL');
  const [sortBy, setSortBy] = useState<CoverageSort>('SYMBOL_ASC');

  useEffect(() => {
    const controller = new AbortController();
    void fetchSymbolCoverage({ signal: controller.signal });
    return () => controller.abort();
  }, [fetchSymbolCoverage]);

  const filteredRows = useMemo(() => {
    const rows = coveragePayload?.symbols ?? [];
    const q = searchTerm.trim().toUpperCase();
    const filtered = rows.filter((row) => {
      if (q && !row.symbol.toUpperCase().includes(q)) return false;
      const cov = row.coverage_state.toUpperCase();
      if (stateFilter === 'LIVE_READY') return cov === 'LIVE_DATA_READY';
      if (stateFilter === 'WAITING') {
        return cov === 'WAITING_FOR_FIRST_TICK' || cov === 'SYMBOL_NOT_SUBSCRIBED';
      }
      if (stateFilter === 'STALE_OR_UNAVAILABLE') {
        return (
          cov === 'LIVE_DATA_STALE' ||
          cov === 'LIVE_DATA_UNAVAILABLE' ||
          cov === 'INSUFFICIENT_MARKET_DATA'
        );
      }
      if (stateFilter === 'AUTH_REQUIRED') return cov === 'AUTHENTICATION_REQUIRED';
      if (stateFilter === 'UNSUPPORTED') return cov === 'SYMBOL_NOT_SUPPORTED';
      return true;
    });

    const sorted = [...filtered];
    sorted.sort((a, b) => {
      if (sortBy === 'SYMBOL_DESC') return b.symbol.localeCompare(a.symbol);
      if (sortBy === 'STATE') return a.coverage_state.localeCompare(b.coverage_state);
      if (sortBy === 'LAST_TICK_DESC') {
        const ta = a.last_observation_timestamp ? Date.parse(a.last_observation_timestamp) : 0;
        const tb = b.last_observation_timestamp ? Date.parse(b.last_observation_timestamp) : 0;
        return tb - ta;
      }
      return a.symbol.localeCompare(b.symbol);
    });
    return sorted;
  }, [coveragePayload, searchTerm, stateFilter, sortBy]);

  const summary = coveragePayload?.summary;

  return (
    <Card subtle className="space-y-3" aria-label="Symbol-Level Live Quote Coverage">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="space-y-0.5">
          <h3 className="text-sm font-bold text-text-primary">Symbol-Level Live Quote Coverage</h3>
          <p className="font-mono text-[11px] text-text-secondary">
            {summary
              ? `${coverageStale && coverageError ? `STALE (${coverageError}) · ` : ''}Fresh Live: ${summary.live_ready} · Waiting/Unsubscribed: ${summary.waiting} · Unsupported: ${summary.unsupported} · Auth Needed: ${summary.auth_required} · Stale/Unavailable: ${summary.stale_or_unavailable}`
              : coverageState === 'loading'
                ? 'Loading symbol coverage...'
                : 'Coverage unavailable.'}
          </p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          loading={coverageState === 'loading'}
          onClick={() => void fetchSymbolCoverage({ expectedBroker: selectedBroker })}
        >
          Refresh Coverage
        </Button>
      </div>

      <SymbolSubscriptionForm
        selectedBroker={selectedBroker}
        ownerAuthorized={ownerAuthorized}
        busy={subscriptionBusy}
        feedback={subscriptionFeedback}
        error={subscriptionError}
        queueInfo={coveragePayload?.subscription_queue}
        onSubscribe={requestSymbolSubscriptions}
      />

      {coverageState === 'loading' && !coveragePayload && (
        <LoadingState label="Loading symbol-level live quote coverage..." rows={3} />
      )}

      {coverageState === 'error' && coverageError && !coveragePayload && (
        <ErrorState
          title="Unable to refresh symbol coverage"
          message={`${coverageError}. Confirmed broker selection is preserved; click Retry to refresh.`}
          onRetry={() => void fetchSymbolCoverage({ expectedBroker: selectedBroker })}
        />
      )}

      {coveragePayload && (
        <>
          <FilterBar>
            <SearchInput
              aria-label="Filter symbols"
              placeholder="Filter symbol..."
              value={searchTerm}
              onChange={(ev) => setSearchTerm(ev.target.value)}
              className="w-44 font-mono"
            />
            <Select
              aria-label="Filter by coverage state"
              value={stateFilter}
              onChange={(ev) => setStateFilter(ev.target.value as CoverageFilter)}
              className="w-48 font-mono"
            >
              <option value="ALL">All states ({coveragePayload.symbols.length})</option>
              <option value="LIVE_READY">Live ready ({summary?.live_ready ?? 0})</option>
              <option value="WAITING">Waiting / Unsubscribed ({summary?.waiting ?? 0})</option>
              <option value="STALE_OR_UNAVAILABLE">
                Stale / Unavailable ({summary?.stale_or_unavailable ?? 0})
              </option>
              <option value="AUTH_REQUIRED">Auth needed ({summary?.auth_required ?? 0})</option>
              <option value="UNSUPPORTED">Unsupported ({summary?.unsupported ?? 0})</option>
            </Select>
            <Select
              aria-label="Sort coverage"
              value={sortBy}
              onChange={(ev) => setSortBy(ev.target.value as CoverageSort)}
              className="w-44 font-mono"
            >
              <option value="SYMBOL_ASC">Sort: Symbol (A-Z)</option>
              <option value="SYMBOL_DESC">Sort: Symbol (Z-A)</option>
              <option value="STATE">Sort: Coverage State</option>
              <option value="LAST_TICK_DESC">Sort: Last Tick</option>
            </Select>
          </FilterBar>

          <SymbolCoverageTable
            rows={filteredRows}
            busy={subscriptionBusy}
            ownerAuthorized={ownerAuthorized}
            onUnsubscribe={unsubscribeSymbol}
          />
        </>
      )}
    </Card>
  );
}
