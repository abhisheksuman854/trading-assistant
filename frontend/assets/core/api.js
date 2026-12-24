/**
 * Shared TradeLens AI frontend API client.
 * Preserves exact candidate resolution, Bearer token attachment, and error semantics.
 */

let remoteSessionTokenProvider = () => null;

export function setRemoteSessionTokenProvider(provider) {
  remoteSessionTokenProvider = typeof provider === 'function' ? provider : () => null;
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
    return [`${proto}//${fmtHost}:8000${cleanPath}`, cleanPath];
  }
  return [cleanPath, `${proto}//${fmtHost}:8000${cleanPath}`];
}

export async function apiFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  const token = remoteSessionTokenProvider();
  if (token) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  const candidates = resolveApiCandidates(path);
  let lastErr = null;
  let lastRes = null;
  for (const url of candidates) {
    try {
      const res = await fetch(url, { ...options, headers, cache: 'no-store' });
      // Never fall through from backend :8000 4xx/5xx to static UI :8080 (prevents fake 501 Method Not Supported).
      return res;
    } catch (err) {
      lastErr = err;
    }
  }
  if (lastRes) return lastRes;
  throw lastErr || new Error('Home Mac backend unreachable');
}
