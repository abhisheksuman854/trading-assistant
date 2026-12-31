import type { ApiErrorPayload } from '../../../types';
import { TradeLensApiError } from '../apiTypes';

export async function applyResponseInterceptor<T>(res: Response): Promise<T> {
  const text = await res.text();
  let parsed: unknown = null;
  if (text.length > 0) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = null;
    }
  }

  if (!res.ok) {
    const errPayload =
      parsed && typeof parsed === 'object' ? (parsed as ApiErrorPayload) : null;
    const msg =
      (typeof errPayload?.error === 'string' && errPayload.error) ||
      (typeof errPayload?.message === 'string' && errPayload.message) ||
      `HTTP ${res.status}`;
    const reasonCode =
      typeof errPayload?.reason_code === 'string' ? errPayload.reason_code : null;

    throw new TradeLensApiError(msg, {
      status: res.status,
      reasonCode,
      payload: errPayload,
    });
  }

  return parsed as T;
}
