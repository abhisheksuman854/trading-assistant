import { useCallback, useEffect, useRef, useState } from 'react';
import type { AsyncStatus } from '../types';

export interface UseApiResult<T, TArgs extends unknown[]> {
  readonly data: T | null;
  readonly status: AsyncStatus;
  readonly error: string | null;
  readonly execute: (...args: TArgs) => Promise<T | null>;
  readonly reset: () => void;
}

export function useApi<T, TArgs extends unknown[] = []>(
  fn: (signal: AbortSignal, ...args: TArgs) => Promise<T>,
): UseApiResult<T, TArgs> {
  const [data, setData] = useState<T | null>(null);
  const [status, setStatus] = useState<AsyncStatus>('idle');
  const [error, setError] = useState<string | null>(null);
  const seqRef = useRef(0);
  const abortRef = useRef<AbortController | null>(null);

  const reset = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    seqRef.current += 1;
    setData(null);
    setStatus('idle');
    setError(null);
  }, []);

  const execute = useCallback(
    async (...args: TArgs): Promise<T | null> => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      const seq = ++seqRef.current;

      setStatus('loading');
      setError(null);
      try {
        const result = await fn(controller.signal, ...args);
        if (seq !== seqRef.current || controller.signal.aborted) {
          return null;
        }
        setData(result);
        setStatus('success');
        return result;
      } catch (err) {
        if (seq !== seqRef.current || controller.signal.aborted) {
          return null;
        }
        const msg = err instanceof Error ? err.message : 'Request failed.';
        setError(msg);
        setStatus('error');
        return null;
      }
    },
    [fn],
  );

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  return { data, status, error, execute, reset };
}
