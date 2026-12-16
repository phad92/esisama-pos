import { describe, expect, it, vi } from 'vitest';
import { EsisamaApiClient } from '@/api/client';
import { ApiClientError } from '@/api/errors';
import type { AuthTokensResponse } from '@/types/api';

function makeJsonResponse(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  });
}

const dummyTokens: AuthTokensResponse = {
  access_token: 'new-access-jwt',
  refresh_token: 'new-refresh-opaque',
  token_type: 'bearer',
  expires_in_seconds: 900,
};

describe('EsisamaApiClient', () => {
  it('attaches X-Request-ID, Authorization, and Idempotency-Key headers', async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) =>
      makeJsonResponse({ ok: true, data: { ping: 'pong' }, meta: { request_id: 'r1', server_time_utc: '2026-12-11T00:00:00Z' } }),
    );
    const client = new EsisamaApiClient('/api/v1', fetchMock);
    client.setTokenAccessor({
      getAccessToken: () => 'jwt-123',
      getRefreshToken: () => 'ref-123',
      onTokensRefreshed: vi.fn(),
      onAuthInvalidated: vi.fn(),
    });

    const data = await client.request<{ ping: string }>('/health/ready', {
      method: 'POST',
      body: { test: 1 },
      idempotencyKey: 'idem-001',
    });

    expect(data).toEqual({ ping: 'pong' });
    const init = fetchMock.mock.calls[0]?.[1];
    const headers = init?.headers as Record<string, string>;
    expect(headers.Authorization).toBe('Bearer jwt-123');
    expect(headers['Idempotency-Key']).toBe('idem-001');
    expect(headers['X-Request-ID']).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  });

  it('deduplicates concurrent 401 refresh rotation and replays failed requests once', async () => {
    let accessToken = 'expired-jwt';
    let refreshToken = 'refresh-1';
    let refreshCalls = 0;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/auth/refresh')) {
        refreshCalls += 1;
        return makeJsonResponse({
          ok: true,
          data: dummyTokens,
          meta: { request_id: 'r-ref', server_time_utc: '2026-12-11T00:00:00Z' },
        });
      }
      const authHeader = (init?.headers as Record<string, string>)?.Authorization;
      if (authHeader === 'Bearer expired-jwt') {
        return makeJsonResponse(
          { ok: false, error: { code: 'TOKEN_EXPIRED', message: 'Expired', request_id: 'r-401' } },
          401,
        );
      }
      return makeJsonResponse({
        ok: true,
        data: { ok: url },
        meta: { request_id: 'r-ok', server_time_utc: '2026-12-11T00:00:00Z' },
      });
    });

    const onInvalidated = vi.fn();
    const client = new EsisamaApiClient('/api/v1', fetchMock);
    client.setTokenAccessor({
      getAccessToken: () => accessToken,
      getRefreshToken: () => refreshToken,
      onTokensRefreshed: (s) => {
        accessToken = s.access_token;
        refreshToken = s.refresh_token;
      },
      onAuthInvalidated: onInvalidated,
    });

    const [a, b] = await Promise.all([
      client.request<{ ok: string }>('/products'),
      client.request<{ ok: string }>('/branches'),
    ]);

    expect(refreshCalls).toBe(1);
    expect(accessToken).toBe('new-access-jwt');
    expect(refreshToken).toBe('new-refresh-opaque');
    expect(onInvalidated).not.toHaveBeenCalled();
    expect(a.ok).toBe('/api/v1/products');
    expect(b.ok).toBe('/api/v1/branches');
  });

  it('invalidates session if refresh token rotation fails and strips unsafe tracebacks', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input).endsWith('/auth/refresh')) {
        return makeJsonResponse(
          {
            ok: false,
            error: {
              code: 'REFRESH_REUSED',
              message: 'Traceback (most recent call last): psycopg.Error SELECT * FROM users',
              request_id: 'r-err',
            },
          },
          401,
        );
      }
      return makeJsonResponse(
        {
          ok: false,
          error: {
            code: 'UNAUTHORIZED',
            message: 'Traceback: SQLAlchemy error',
            request_id: 'r-401-2',
          },
        },
        401,
      );
    });

    const onInvalidated = vi.fn();
    const client = new EsisamaApiClient('/api/v1', fetchMock);
    client.setTokenAccessor({
      getAccessToken: () => 'bad-jwt',
      getRefreshToken: () => 'revoked-ref',
      onTokensRefreshed: vi.fn(),
      onAuthInvalidated: onInvalidated,
    });

    await expect(client.request('/reports/daily')).rejects.toThrow(ApiClientError);
    expect(onInvalidated).toHaveBeenCalledTimes(1);

    try {
      await client.request('/reports/daily');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiClientError);
      const apiErr = err as ApiClientError;
      expect(apiErr.message).not.toMatch(/Traceback|SQLAlchemy|psycopg/i);
    }
  });
});
