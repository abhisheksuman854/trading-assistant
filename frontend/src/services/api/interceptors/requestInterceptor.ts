import { resolveApiCandidates } from '../../../config/apiConfig';
import type { ApiRequestOptions } from '../../../types';
import type { PreparedRequest } from '../apiTypes';

type TokenProvider = () => string | null;
type SecretProvider = () => string;

let remoteSessionTokenProvider: TokenProvider = () => null;
let ownerSecretProvider: SecretProvider = () => '';

export function setRemoteSessionTokenProvider(provider: TokenProvider): void {
  remoteSessionTokenProvider = provider;
}

export function setOwnerSecretProvider(provider: SecretProvider): void {
  ownerSecretProvider = provider;
}

export function resetAuthProviders(): void {
  remoteSessionTokenProvider = () => null;
  ownerSecretProvider = () => '';
}

export function applyRequestInterceptor(
  path: string,
  options: ApiRequestOptions = {},
  signal?: AbortSignal,
): PreparedRequest {
  const method = options.method ?? 'GET';
  const headers = new Headers(options.headers);
  if (!headers.has('Accept')) {
    headers.set('Accept', 'application/json');
  }

  const token = remoteSessionTokenProvider();
  if (token) {
    headers.set('Authorization', `Bearer ${token}`);
  }

  if (options.ownerAuth === true) {
    const secret = ownerSecretProvider();
    if (secret.length > 0) {
      headers.set('X-TradeLens-Owner-Secret', secret);
    }
  }

  let body: BodyInit | undefined;
  if (options.body !== undefined) {
    if (typeof options.body === 'string') {
      body = options.body;
    } else {
      if (!headers.has('Content-Type')) {
        headers.set('Content-Type', 'application/json');
      }
      body = JSON.stringify(options.body);
    }
  }

  return {
    urlCandidates: resolveApiCandidates(path),
    init: {
      method,
      headers,
      body,
      signal,
      cache: 'no-store',
    },
  };
}
