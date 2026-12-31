export const DEFAULT_API_TIMEOUT_MS = 15_000;

export function resolveApiCandidates(path: string): string[] {
  const cleanPath = path.startsWith('/') ? path : `/${path}`;
  if (typeof window === 'undefined') {
    return [`http://127.0.0.1:8000${cleanPath}`];
  }
  if (window.location.protocol === 'file:') {
    return [`http://127.0.0.1:8000${cleanPath}`];
  }
  const host = window.location.hostname || '127.0.0.1';
  const proto = window.location.protocol === 'https:' ? 'https:' : 'http:';
  const fmtHost = host.includes(':') && !host.startsWith('[') ? `[${host}]` : host;
  if (window.location.port === '8080' || window.location.port === '8081') {
    // Dedicated static UI server (:8080/:8081) has no API handlers; route directly to backend :8000.
    return [`${proto}//${fmtHost}:8000${cleanPath}`];
  }
  return [cleanPath, `${proto}//${fmtHost}:8000${cleanPath}`];
}
