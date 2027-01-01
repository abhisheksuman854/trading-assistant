import { type FormEvent, useState } from 'react';
import { StatusIndicator } from '../../../components/shared';
import { Button, Card, Input } from '../../../components/ui';
import { TradeLensApiError } from '../../../services/api/apiTypes';
import { brokerApi } from '../../../services/api/endpoints/brokerApi';
import {
  resetAuthProviders,
  setOwnerSecretProvider,
} from '../../../services/api/interceptors/requestInterceptor';
import { useAppStore } from '../../../stores/useAppStore';

// Kept strictly in module memory (never written to localStorage/sessionStorage or URLs).
let inMemoryOwnerSecret = '';

export function clearInMemoryOwnerSecret(): void {
  inMemoryOwnerSecret = '';
  resetAuthProviders();
}

export function OwnerAuthCard() {
  const ownerAuthStatus = useAppStore((s) => s.ownerAuthStatus);
  const setOwnerAuthStatus = useAppStore((s) => s.setOwnerAuthStatus);

  const [secretInput, setSecretInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const authorized = ownerAuthStatus === 'authorized';

  const statusMeta = (() => {
    switch (ownerAuthStatus) {
      case 'authorized':
        return { label: 'Owner Auth: Authorized', variant: 'success' as const };
      case 'invalid':
        return { label: 'Owner Auth: Invalid', variant: 'danger' as const };
      case 'expired':
        return { label: 'Owner Auth: Expired', variant: 'danger' as const };
      case 'remote_readonly':
        return { label: 'Remote Read-Only', variant: 'neutral' as const };
      default:
        return { label: 'Owner Auth Required', variant: 'warning' as const };
    }
  })();

  const handleUnlock = async (ev: FormEvent<HTMLFormElement>) => {
    ev.preventDefault();
    const candidate = secretInput.trim();
    if (!candidate) {
      setErrorMessage('Enter the Home Mac Owner Secret to unlock.');
      return;
    }

    setBusy(true);
    setErrorMessage(null);
    try {
      await brokerApi.verifyOwnerSecret(candidate);
      inMemoryOwnerSecret = candidate;
      setOwnerSecretProvider(() => inMemoryOwnerSecret);
      setSecretInput('');
      setOwnerAuthStatus('authorized');
    } catch (err) {
      clearInMemoryOwnerSecret();
      setSecretInput('');
      if (err instanceof TradeLensApiError && err.status === 401) {
        setOwnerAuthStatus('invalid');
        setErrorMessage('Invalid Owner Secret. Please try again.');
      } else if (err instanceof TradeLensApiError && err.status === 403) {
        setOwnerAuthStatus('remote_readonly');
        setErrorMessage('Remote session is read-only. Home Mac owner access is not permitted.');
      } else {
        setOwnerAuthStatus('required');
        setErrorMessage(
          err instanceof Error
            ? `Unable to verify Owner Secret: ${err.message}`
            : 'Unable to verify Owner Secret.',
        );
      }
    } finally {
      setBusy(false);
    }
  };

  const handleLock = () => {
    clearInMemoryOwnerSecret();
    setSecretInput('');
    setErrorMessage(null);
    setOwnerAuthStatus('required');
  };

  return (
    <Card subtle className="space-y-2.5" aria-label="Owner Authentication">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-bold text-text-primary">Home Mac Owner Access</span>
            <StatusIndicator label={statusMeta.label} variant={statusMeta.variant} />
          </div>
          <p className="text-[11px] text-text-secondary">
            Owner authentication unlocks local settings such as broker selection (held in memory only). It is separate from broker login and never authenticates any broker.
          </p>
        </div>

        {authorized && (
          <Button variant="secondary" size="sm" onClick={handleLock}>
            Lock
          </Button>
        )}
      </div>

      {!authorized && (
        <form onSubmit={(ev) => void handleUnlock(ev)} className="flex flex-wrap items-center gap-2">
          <Input
            id="ownerSecretUnlockInput"
            type="password"
            autoComplete="off"
            aria-label="Home Mac Owner Secret"
            placeholder="Enter Home Mac Owner Secret"
            value={secretInput}
            onChange={(ev) => setSecretInput(ev.target.value)}
            disabled={busy || ownerAuthStatus === 'remote_readonly'}
            className="min-w-[220px] flex-1"
          />
          <Button
            type="submit"
            variant="primary"
            size="sm"
            loading={busy}
            disabled={ownerAuthStatus === 'remote_readonly'}
          >
            Unlock Owner Access
          </Button>
        </form>
      )}

      {errorMessage && (
        <p role="alert" className="text-xs text-danger">
          {errorMessage}
        </p>
      )}
    </Card>
  );
}
