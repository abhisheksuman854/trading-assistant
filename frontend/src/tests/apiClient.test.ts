import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiRequest } from '../services/api/apiClient';
import { TradeLensApiError } from '../services/api/apiTypes';
import {
  resetAuthProviders,
  setOwnerSecretProvider,
  setRemoteSessionTokenProvider,
} from '../services/api/interceptors/requestInterceptor';

describe('TradeLens Centralized API Client', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
    resetAuthProviders();
  });

  it('attaches Bearer token and X-TradeLens-Owner-Secret only when ownerAuth is true', async () => {
    setRemoteSessionTokenProvider(() => 'remote-tok-1');
    setOwnerSecretProvider(() => 'owner-sec-1');

    const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async () => {
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    await apiRequest<{ ok: boolean }>('/api/brokers/status');
    const firstInit = fetchMock.mock.calls[0]?.[1];
    expect(firstInit).toBeDefined();
    const firstHeaders = new Headers(firstInit?.headers);
    expect(firstHeaders.get('Authorization')).toBe('Bearer remote-tok-1');
    expect(firstHeaders.get('X-TradeLens-Owner-Secret')).toBeNull();
    expect(firstInit?.cache).toBe('no-store');

    await apiRequest<{ ok: boolean }>('/api/brokers/preferences', {
      method: 'POST',
      ownerAuth: true,
      body: { purpose: 'market_data', provider_id: 'angel_one' },
    });
    const secondInit = fetchMock.mock.calls[1]?.[1];
    expect(secondInit).toBeDefined();
    const secondHeaders = new Headers(secondInit?.headers);
    expect(secondHeaders.get('X-TradeLens-Owner-Secret')).toBe('owner-sec-1');
    expect(secondHeaders.get('Content-Type')).toBe('application/json');
  });

  it('preserves backend HTTP error and reason_code without retrying', async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({ error: 'Owner auth required', reason_code: 'OWNER_AUTH_REQUIRED' }),
        { status: 401 },
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    await expect(
      apiRequest('/api/brokers/preferences', { method: 'POST', ownerAuth: true, body: {} }),
    ).rejects.toMatchObject({
      name: 'TradeLensApiError',
      status: 401,
      reasonCode: 'OWNER_AUTH_REQUIRED',
      message: 'Owner auth required',
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('handles explicit AbortController cancellation cleanly', async () => {
    const controller = new AbortController();
    controller.abort();

    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);

    try {
      await apiRequest('/api/health', { signal: controller.signal });
      expect.unreachable('Expected TradeLensApiError');
    } catch (err) {
      expect(err).toBeInstanceOf(TradeLensApiError);
      expect((err as TradeLensApiError).isAborted).toBe(true);
      expect(fetchMock).not.toHaveBeenCalled();
    }
  });

  it('aborts and classifies timeouts without fabricating fallback data', async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn((_url: string, init?: RequestInit) => {
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          reject(new DOMException('Aborted', 'AbortError'));
        });
      });
    });
    vi.stubGlobal('fetch', fetchMock);

    const promise = apiRequest('/api/health', { timeoutMs: 25 });
    const assertion = expect(promise).rejects.toMatchObject({
      name: 'TradeLensApiError',
      isTimeout: true,
    });
    await vi.advanceTimersByTimeAsync(30);
    await assertion;
  });
});
