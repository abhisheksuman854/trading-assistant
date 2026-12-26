/**
 * Shared TradeLens AI frontend API client.
 * Preserves exact candidate resolution, Bearer token attachment, and error semantics.
 */

let remoteSessionTokenProvider = () => null;
let ownerSecretProvider = () => '';

export function setRemoteSessionTokenProvider(provider) {
  remoteSessionTokenProvider = typeof provider === 'function' ? provider : () => null;
}

export function setOwnerSecretProvider(provider) {
  ownerSecretProvider = typeof provider === 'function' ? provider : () => '';
}

export function resolveApiCandidates(path) {
  const cleanPath = path.startsWith('/') ? path : '/' + path;
  if (window.location.protocol === 'file:') {
    return ['http://127.0.0.1:8000' + cleanPath];
  }
  const host = window.location.hostname || '127.0.0.1';
  const proto = window.location.protocol === 'https:' ? 'https:' : 'http:';
  const fmtHost = host.includes(':') && !host.startsWith('[') ? `[${host}]` : host;
  if (window.location.port === '8080' || window.location.port === '8081') {
    // Dedicated static UI server (:8080/:8081) has no API handlers and returns 501 on POST.
    // Never fall through to cleanPath on the static port when backend :8000 rejects or fails.
    return [`${proto}//${fmtHost}:8000${cleanPath}`];
  }
  return [cleanPath, `${proto}//${fmtHost}:8000${cleanPath}`];
}

export async function apiFetch(path, options = {}) {
  const { ownerAuth = false, headers: rawHeaders, ...fetchOptions } = options;
  const headers = new Headers(rawHeaders || {});
  const token = remoteSessionTokenProvider();
  if (token) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  if (ownerAuth === true) {
    const ownerSecret = ownerSecretProvider();
    if (typeof ownerSecret === 'string' && ownerSecret.length > 0) {
      headers.set('X-TradeLens-Owner-Secret', ownerSecret);
    }
  }
  const candidates = resolveApiCandidates(path);
  let lastErr = null;
  let lastRes = null;
  for (const url of candidates) {
    try {
      const res = await fetch(url, { ...fetchOptions, headers, cache: 'no-store' });
      // Never fall through from backend :8000 4xx/5xx to static UI :8080 (prevents fake 501 Method Not Supported).
      return res;
    } catch (err) {
      lastErr = err;
    }
  }
  if (lastRes) return lastRes;
  throw lastErr || new Error('Home Mac backend unreachable');
}
