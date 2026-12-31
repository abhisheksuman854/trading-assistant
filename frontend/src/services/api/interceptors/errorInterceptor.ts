import { TradeLensApiError } from '../apiTypes';

export function applyErrorInterceptor(
  err: unknown,
  { timedOut = false }: { timedOut?: boolean } = {},
): TradeLensApiError {
  if (err instanceof TradeLensApiError) {
    return err;
  }
  if (timedOut) {
    return new TradeLensApiError('Request timed out contacting TradeLens backend.', {
      isTimeout: true,
    });
  }
  if (err instanceof DOMException && err.name === 'AbortError') {
    return new TradeLensApiError('Request was cancelled.', { isAborted: true });
  }
  if (err instanceof Error) {
    return new TradeLensApiError(err.message || 'TradeLens backend unreachable.');
  }
  return new TradeLensApiError('TradeLens backend unreachable.');
}
