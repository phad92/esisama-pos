import type { ApiSuccessEnvelope } from '@esisama/contracts';
import type { AuthTokensResponse } from '@/types/api';
import { generateUuidV7 } from '@/utils/uuidv7';
import { ApiClientError, parseApiErrorResponse } from './errors';

export type FetchImpl = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

export interface TokenAccessor {
  getAccessToken: () => string | null;
  getRefreshToken: () => string | null;
  onTokensRefreshed: (tokens: AuthTokensResponse) => void;
  onAuthInvalidated: () => void;
}

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PATCH' | 'PUT' | 'DELETE';
  body?: unknown;
  query?: Record<string, string | number | boolean | null | undefined>;
  idempotencyKey?: string;
  skipAuth?: boolean;
  skipRefreshRetry?: boolean;
  headers?: Record<string, string>;
}

const DEFAULT_BASE_URL = '/api/v1';

function resolveBaseUrl(): string {
  const configured = import.meta.env.VITE_API_BASE_URL;
  if (typeof configured === 'string' && configured.trim().length > 0) {
    return configured.replace(/\/+$/, '');
  }
  return DEFAULT_BASE_URL;
}

function buildUrl(baseUrl: string, path: string, query?: RequestOptions['query']): string {
  const normalizedPath = path.startsWith('/') ? path : `/${path}`;
  const full = `${baseUrl}${normalizedPath}`;
  if (!query) return full;

  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v !== undefined && v !== null && v !== '') {
      params.set(k, String(v));
    }
  }
  const qs = params.toString();
  return qs ? `${full}?${qs}` : full;
}

function isSuccessEnvelope<T>(val: unknown): val is ApiSuccessEnvelope<T> {
  return typeof val === 'object' && val !== null && (val as { ok?: unknown }).ok === true && 'data' in val;
}

export class EsisamaApiClient {
  private readonly baseUrl: string;
  private fetchImpl: FetchImpl;
  private tokenAccessor: TokenAccessor | null = null;
  private refreshInFlight: Promise<boolean> | null = null;

  constructor(baseUrl: string = resolveBaseUrl(), fetchImpl?: FetchImpl) {
    this.baseUrl = baseUrl;
    this.fetchImpl = fetchImpl ?? ((input, init) => globalThis.fetch(input, init));
  }

  public setTokenAccessor(accessor: TokenAccessor): void {
    this.tokenAccessor = accessor;
  }

  public setFetchImpl(fetchImpl: FetchImpl): void {
    this.fetchImpl = fetchImpl;
  }

  public resetFetchImpl(): void {
    this.fetchImpl = (input, init) => globalThis.fetch(input, init);
  }

  public async request<T>(path: string, options: RequestOptions = {}): Promise<T> {
    const { parsed } = await this.execute(path, options, 'application/json');

    if (isSuccessEnvelope<T>(parsed)) {
      return parsed.data;
    }

    return parsed as T;
  }

  public async requestText(path: string, options: RequestOptions = {}): Promise<string> {
    const { rawText } = await this.execute(path, options, 'text/csv, text/plain, */*');
    return rawText;
  }

  private async execute(
    path: string,
    options: RequestOptions,
    acceptHeader: string,
  ): Promise<{ rawText: string; parsed: unknown }> {
    const method = options.method ?? 'GET';
    const requestId = generateUuidV7();
    const url = buildUrl(this.baseUrl, path, options.query);

    const headers: Record<string, string> = {
      Accept: acceptHeader,
      'X-Request-ID': requestId,
      ...options.headers,
    };

    if (options.body !== undefined) {
      headers['Content-Type'] = 'application/json';
    }

    if (options.idempotencyKey) {
      headers['Idempotency-Key'] = options.idempotencyKey;
    }

    const accessToken = !options.skipAuth ? this.tokenAccessor?.getAccessToken() ?? null : null;
    if (accessToken) {
      headers.Authorization = `Bearer ${accessToken}`;
    }

    let response: Response;
    try {
      response = await this.fetchImpl(url, {
        method,
        headers,
        credentials: 'include',
        body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      });
    } catch {
      throw new ApiClientError({
        code: 'NETWORK_UNREACHABLE',
        status: 0,
        requestId,
        message: 'Unable to reach Esisama Cloud API. Check network connectivity.',
      });
    }

    if (
      response.status === 401 &&
      !options.skipAuth &&
      !options.skipRefreshRetry &&
      this.tokenAccessor?.getRefreshToken()
    ) {
      const refreshed = await this.attemptTokenRefresh();
      if (refreshed) {
        return this.execute(path, { ...options, skipRefreshRetry: true }, acceptHeader);
      }
      this.tokenAccessor.onAuthInvalidated();
    }

    const rawText = await response.text();
    let parsed: unknown = null;
    if (rawText.length > 0) {
      try {
        parsed = JSON.parse(rawText) as unknown;
      } catch {
        parsed = null;
      }
    }

    const responseReqId = response.headers.get('X-Request-ID') ?? requestId;

    if (!response.ok) {
      throw parseApiErrorResponse(parsed, response.status, responseReqId);
    }

    return { rawText, parsed };
  }

  private async attemptTokenRefresh(): Promise<boolean> {
    if (this.refreshInFlight) {
      return this.refreshInFlight;
    }

    const runRefresh = async (): Promise<boolean> => {
      const refreshToken = this.tokenAccessor?.getRefreshToken() ?? null;
      if (!refreshToken) return false;

      try {
        const tokens = await this.request<AuthTokensResponse>('/auth/refresh', {
          method: 'POST',
          body: { refresh_token: refreshToken },
          skipAuth: true,
          skipRefreshRetry: true,
        });
        this.tokenAccessor?.onTokensRefreshed(tokens);
        return true;
      } catch {
        return false;
      } finally {
        this.refreshInFlight = null;
      }
    };

    this.refreshInFlight = runRefresh();
    return this.refreshInFlight;
  }
}

export const apiClient = new EsisamaApiClient();
