export interface ApiRequestOptions {
  readonly method?: 'GET' | 'POST' | 'PUT' | 'DELETE';
  readonly headers?: Record<string, string>;
  readonly body?: unknown;
  readonly ownerAuth?: boolean;
  readonly signal?: AbortSignal;
  readonly timeoutMs?: number;
}

export interface ApiErrorPayload {
  readonly error?: string;
  readonly message?: string;
  readonly reason_code?: string;
  readonly [key: string]: unknown;
}
