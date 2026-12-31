import { DEFAULT_API_TIMEOUT_MS } from '../../config/apiConfig';
import type { ApiRequestOptions } from '../../types';
import { TradeLensApiError } from './apiTypes';
import { applyErrorInterceptor } from './interceptors/errorInterceptor';
import { applyRequestInterceptor } from './interceptors/requestInterceptor';
import { applyResponseInterceptor } from './interceptors/responseInterceptor';

export async function apiRequest<T>(
  path: string,
  options: ApiRequestOptions = {},
): Promise<T> {
  const timeoutMs = options.timeoutMs ?? DEFAULT_API_TIMEOUT_MS;
  const controller = new AbortController();
  let timedOut = false;

  const onExternalAbort = () => controller.abort();
  if (options.signal) {
    if (options.signal.aborted) {
      throw new TradeLensApiError('Request was cancelled.', { isAborted: true });
    }
    options.signal.addEventListener('abort', onExternalAbort, { once: true });
  }

  const timer =
    timeoutMs > 0
      ? setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs)
      : null;

  try {
    const prepared = applyRequestInterceptor(path, options, controller.signal);
    let lastNetworkErr: unknown = null;

    for (const url of prepared.urlCandidates) {
      try {
        const res = await fetch(url, prepared.init);
        // Never fall through from backend 4xx/5xx to another candidate URL.
        return await applyResponseInterceptor<T>(res);
      } catch (err) {
        if (err instanceof TradeLensApiError) {
          throw err;
        }
        if (timedOut || controller.signal.aborted) {
          throw applyErrorInterceptor(err, { timedOut });
        }
        lastNetworkErr = err;
      }
    }

    throw applyErrorInterceptor(lastNetworkErr, { timedOut });
  } catch (err) {
    throw applyErrorInterceptor(err, { timedOut });
  } finally {
    if (timer !== null) {
      clearTimeout(timer);
    }
    if (options.signal) {
      options.signal.removeEventListener('abort', onExternalAbort);
    }
  }
}
