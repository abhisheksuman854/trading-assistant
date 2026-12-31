import { useState, type FormEvent } from 'react';
import { Button, Input } from '../../../components/ui';
import type { SubscriptionsResponse } from '../../../types';

export interface SymbolSubscriptionFormProps {
  readonly selectedBroker: string | null;
  readonly ownerAuthorized: boolean;
  readonly busy: boolean;
  readonly feedback: string | null;
  readonly error: string | null;
  readonly queueInfo?: SubscriptionsResponse;
  readonly onSubscribe: (symbols: readonly string[], exchange?: string) => Promise<unknown>;
}

export function SymbolSubscriptionForm({
  selectedBroker,
  ownerAuthorized,
  busy,
  feedback,
  error,
  queueInfo,
  onSubscribe,
}: SymbolSubscriptionFormProps) {
  const [rawInput, setRawInput] = useState('');
  const [validationError, setValidationError] = useState<string | null>(null);

  const handleSubmit = async (ev: FormEvent<HTMLFormElement>) => {
    ev.preventDefault();
    if (busy) return;
    const symbols = Array.from(
      new Set(
        rawInput
          .split(',')
          .map((s) => s.trim().toUpperCase())
          .filter(Boolean),
      ),
    );
    if (symbols.length === 0) {
      setValidationError('Enter at least one NSE symbol (e.g. TCS, INFY) before clicking Subscribe.');
      return;
    }
    setValidationError(null);
    const res = await onSubscribe(symbols, 'NSE');
    if (res && typeof res === 'object' && 'ok' in res && (res as { ok?: boolean }).ok) {
      setRawInput('');
    }
  };

  const displayError = validationError ?? error;

  return (
    <div className="space-y-1.5">
      <form onSubmit={(ev) => void handleSubmit(ev)} className="flex flex-wrap items-center gap-2">
        <Input
          id="brokersSubSymbolInput"
          aria-label="NSE symbols to subscribe"
          placeholder="Add NSE symbols (e.g. TCS, INFY, MARUTI)"
          value={rawInput}
          onChange={(ev) => {
            setRawInput(ev.target.value);
            if (validationError) setValidationError(null);
          }}
          disabled={busy}
          className="min-w-[240px] flex-1 font-mono"
        />
        <Button
          type="submit"
          variant="primary"
          size="sm"
          loading={busy}
          disabled={busy || !selectedBroker}
        >
          Subscribe
        </Button>
      </form>

      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-text-secondary">
        <span>
          {!selectedBroker
            ? 'Select a market-data broker above before subscribing to NSE symbols. Never auto-subscribes on load.'
            : !ownerAuthorized
              ? 'Unlock TradeLens Owner Auth before requesting live symbol subscriptions.'
              : 'Enter NSE symbols and click Subscribe to request live updates. Baseline subscriptions remain protected.'}
        </span>
        {queueInfo && (
          <span className="font-mono">
            Active: {queueInfo.active_count}/{queueInfo.broker_subscription_limit} · Queue cap: {queueInfo.queue_capacity}
          </span>
        )}
      </div>

      {feedback && (
        <p className="text-[11px] font-mono text-success" role="status">
          {feedback}
        </p>
      )}
      {displayError && (
        <p className="text-[11px] font-mono text-danger" role="alert">
          {displayError}
        </p>
      )}
    </div>
  );
}
