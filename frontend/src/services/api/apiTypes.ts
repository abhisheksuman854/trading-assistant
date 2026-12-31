import type { ApiErrorPayload } from '../../types';

export class TradeLensApiError extends Error {
  readonly status: number;
  readonly reasonCode: string | null;
  readonly payload: ApiErrorPayload | null;
  readonly isAborted: boolean;
  readonly isTimeout: boolean;

  constructor(
    message: string,
    options: {
      status?: number;
      reasonCode?: string | null;
      payload?: ApiErrorPayload | null;
      isAborted?: boolean;
      isTimeout?: boolean;
    } = {},
  ) {
    super(message);
    this.name = 'TradeLensApiError';
    this.status = options.status ?? 0;
    this.reasonCode = options.reasonCode ?? null;
    this.payload = options.payload ?? null;
    this.isAborted = Boolean(options.isAborted);
    this.isTimeout = Boolean(options.isTimeout);
  }
}

export interface PreparedRequest {
  readonly urlCandidates: readonly string[];
  readonly init: RequestInit;
}
