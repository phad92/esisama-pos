import type {
  ApiErrorEnvelope,
  ApiSuccessEnvelope,
  CursorPaginationMeta,
  EntitlementSnapshotEnvelope,
  EsisamaProductVariantDto,
  MomoInitiateRequest,
  MomoPaymentStatusResponse,
  SupervisorMomoOverrideRequest,
  SyncCashierCredentialDto,
  SyncPushRequest,
  SyncPushResponse,
  TaxConfigurationDto,
} from '@esisama/contracts';
import { generateUuidv7 } from '../../local-db/uuidv7.js';

export interface EsisamaSyncClientConfig {
  baseUrl: string;
  terminalId: string;
  terminalSecret: string;
  clientVersion?: string;
  schemaVersion?: number;
  timeoutMs?: number;
}

export interface CompatibilityResponse {
  status: 'SUPPORTED' | 'UPGRADE_RECOMMENDED' | 'UNSUPPORTED';
  min_supported_version: string;
  latest_version: string;
  channel: string;
}

export interface TerminalPairResponse {
  tenant_id: string;
  tenant_name: string;
  branch_id: string;
  branch_code: string;
  register_id: string;
  terminal_id: string;
  terminal_code: string;
  terminal_secret: string;
  key_prefix: string;
  entitlement_public_key_pem: string;
  paired_at_utc: string;
}

/**
 * Exchanges a single-use `ESI-XXXX-XXXX` pairing code with Esisama Cloud
 * (`POST /api/v1/terminals/pair`) for freshly rotated terminal credentials.
 */
export async function pairTerminalWithCode(
  baseUrl: string,
  pairingCode: string,
  deviceName?: string,
  timeoutMs = 10_000,
): Promise<TerminalPairResponse> {
  const normalizedBase = baseUrl.replace(/\/+$/, '');
  const url = `${normalizedBase}/api/v1/terminals/pair`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);

  try {
    const res = await fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Request-ID': generateUuidv7(),
      },
      body: JSON.stringify({
        pairing_code: pairingCode.trim().toUpperCase(),
        ...(deviceName?.trim() ? { device_name: deviceName.trim() } : {}),
      }),
      signal: controller.signal,
    });
    const text = await res.text();
    let parsed: unknown = null;
    try {
      parsed = text ? JSON.parse(text) : null;
    } catch {
      parsed = null;
    }
    if (!res.ok) {
      const errEnv = parsed as Partial<ApiErrorEnvelope> | null;
      const code = errEnv?.error?.code ?? `HTTP_${res.status}`;
      const msg = errEnv?.error?.message ?? (text.slice(0, 200) || `HTTP ${res.status}`);
      throw new SyncHttpError(res.status, '/api/v1/terminals/pair', code, msg);
    }
    if (
      parsed &&
      typeof parsed === 'object' &&
      'ok' in parsed &&
      (parsed as ApiSuccessEnvelope<TerminalPairResponse>).ok === true &&
      'data' in parsed
    ) {
      return (parsed as ApiSuccessEnvelope<TerminalPairResponse>).data;
    }
    return parsed as TerminalPairResponse;
  } finally {
    clearTimeout(timer);
  }
}

export interface SyncBootstrapData {
  tenant?: {
    id?: string;
    name?: string;
    currency_code?: string;
    tin?: string | null;
    prices_include_tax?: boolean;
  };
  branch?: {
    id?: string;
    code?: string;
    register_id?: string;
    terminal_id?: string;
    terminal_code?: string;
  };
  currency?: string;
  prices_include_tax?: boolean;
  branch_code?: string;
  terminal_code?: string;
  tax_configurations: TaxConfigurationDto[];
  products: EsisamaProductVariantDto[];
  cashiers: Array<
    SyncCashierCredentialDto & {
      surname?: string;
      othernames?: string;
      phone?: string;
      expires_at_utc?: string;
    }
  >;
  entitlement_snapshot?: EntitlementSnapshotEnvelope | null;
  pagination: CursorPaginationMeta;
  server_time_utc: string;
}

export interface SyncChangesData {
  products: EsisamaProductVariantDto[];
  tax_configurations?: TaxConfigurationDto[];
  cashiers: Array<
    SyncCashierCredentialDto & {
      surname?: string;
      othernames?: string;
      phone?: string;
      expires_at_utc?: string;
    }
  >;
  revoked_user_ids?: string[];
  payment_updates?: Array<{
    payment_id: string;
    sale_id: string;
    status: 'pending' | 'confirmed' | 'failed' | 'timed_out' | 'reversed';
    provider_ref?: string | null;
    confirmed_at_utc?: string | null;
  }>;
  entitlement_snapshot?: EntitlementSnapshotEnvelope | null;
  pagination: CursorPaginationMeta;
  server_time_utc: string;
}

export class SyncHttpError extends Error {
  constructor(
    public readonly status: number,
    public readonly route: string,
    public readonly errorCode: string,
    message: string,
  ) {
    super(`Esisama API HTTP ${status} (${errorCode}) on ${route}: ${message}`);
    this.name = 'SyncHttpError';
  }

  get isRetryable(): boolean {
    return this.status === 408 || this.status === 429 || this.status >= 500;
  }

  get isUpgradeRequired(): boolean {
    return this.status === 426;
  }
}

/**
 * HTTP client for the Esisama Cloud FastAPI `/api/v1` protocol.
 * Authenticates terminals via `X-Esisama-Terminal-Id` and `X-Esisama-Terminal-Secret`
 * and sends `Idempotency-Key` + compatibility headers.
 */
export class EsisamaSyncClient {
  private readonly baseUrl: string;
  private readonly clientVersion: string;
  private readonly schemaVersion: number;
  private readonly timeoutMs: number;

  constructor(private readonly config: EsisamaSyncClientConfig) {
    this.baseUrl = config.baseUrl.replace(/\/+$/, '');
    this.clientVersion = config.clientVersion ?? '1.0.0';
    this.schemaVersion = config.schemaVersion ?? 1;
    this.timeoutMs = config.timeoutMs ?? 10_000;
  }

  async checkCompatibility(): Promise<CompatibilityResponse> {
    const { data } = await this.request<CompatibilityResponse>('GET', '/api/v1/health/compatibility');
    return data;
  }

  async getEntitlementSnapshot(): Promise<{ snapshot: EntitlementSnapshotEnvelope; serverTimeUtc: string }> {
    const { data, serverTimeUtc } = await this.request<EntitlementSnapshotEnvelope>(
      'GET',
      '/api/v1/entitlements/snapshot',
    );
    return { snapshot: data, serverTimeUtc };
  }

  async bootstrap(cursor: string | null = null, limit = 200): Promise<SyncBootstrapData> {
    const params = new URLSearchParams({ limit: String(limit) });
    if (cursor) params.set('cursor', cursor);
    const { data, serverTimeUtc } = await this.request<SyncBootstrapData>(
      'GET',
      '/api/v1/sync/bootstrap',
      undefined,
      params.toString(),
    );
    return {
      ...data,
      server_time_utc: data.server_time_utc ?? serverTimeUtc,
    };
  }

  async getChanges(cursor: string | null, limit = 200): Promise<SyncChangesData> {
    const params = new URLSearchParams({ limit: String(limit) });
    if (cursor) params.set('cursor', cursor);
    const { data, serverTimeUtc } = await this.request<SyncChangesData>(
      'GET',
      '/api/v1/sync/changes',
      undefined,
      params.toString(),
    );
    return {
      ...data,
      server_time_utc: data.server_time_utc ?? serverTimeUtc,
    };
  }

  async pushOutbox(
    payload: SyncPushRequest,
    idempotencyKey: string = generateUuidv7(),
  ): Promise<{ data: SyncPushResponse; serverTimeUtc: string }> {
    return this.request<SyncPushResponse>('POST', '/api/v1/sync/push', payload, undefined, {
      'Idempotency-Key': idempotencyKey,
    });
  }

  async ackCursor(streamName: string, cursor: string): Promise<void> {
    await this.request('POST', '/api/v1/sync/ack', { stream: streamName, cursor });
  }

  async initiateMomoPayment(
    req: MomoInitiateRequest,
  ): Promise<MomoPaymentStatusResponse> {
    const { data } = await this.request<MomoPaymentStatusResponse>(
      'POST',
      '/api/v1/payments/momo/initiate',
      req,
      undefined,
      { 'Idempotency-Key': req.idempotency_key },
    );
    return data;
  }

  async getMomoPaymentStatus(paymentId: string): Promise<MomoPaymentStatusResponse> {
    const { data } = await this.request<MomoPaymentStatusResponse>(
      'GET',
      `/api/v1/payments/${encodeURIComponent(paymentId)}/status`,
    );
    return data;
  }

  async supervisorMomoOverride(
    paymentId: string,
    req: SupervisorMomoOverrideRequest,
  ): Promise<MomoPaymentStatusResponse> {
    const { data } = await this.request<MomoPaymentStatusResponse>(
      'POST',
      `/api/v1/payments/${encodeURIComponent(paymentId)}/supervisor-override`,
      req,
    );
    return data;
  }

  private async request<T>(
    method: 'GET' | 'POST',
    route: string,
    payload?: unknown,
    query?: string,
    extraHeaders: Record<string, string> = {},
  ): Promise<{ data: T; serverTimeUtc: string }> {
    const url = `${this.baseUrl}${route}${query ? `?${query}` : ''}`;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);

    try {
      const res = await fetch(url, {
        method,
        headers: {
          'Content-Type': 'application/json',
          'X-Esisama-Terminal-Id': this.config.terminalId,
          'X-Esisama-Terminal-Secret': this.config.terminalSecret,
          'X-Esisama-Client-Version': this.clientVersion,
          'X-Esisama-Schema-Version': String(this.schemaVersion),
          'X-Request-ID': generateUuidv7(),
          ...extraHeaders,
        },
        body: payload === undefined ? undefined : JSON.stringify(payload),
        signal: controller.signal,
      });

      const text = await res.text();
      let parsed: unknown = null;
      try {
        parsed = text ? JSON.parse(text) : null;
      } catch {
        parsed = null;
      }

      if (!res.ok) {
        const errEnv = parsed as Partial<ApiErrorEnvelope> | null;
        const code = errEnv?.error?.code ?? `HTTP_${res.status}`;
        const msg = errEnv?.error?.message ?? (text.slice(0, 200) || `HTTP ${res.status}`);
        throw new SyncHttpError(res.status, route, code, msg);
      }

      if (
        parsed &&
        typeof parsed === 'object' &&
        'ok' in parsed &&
        (parsed as ApiSuccessEnvelope<T>).ok === true &&
        'data' in parsed
      ) {
        const env = parsed as ApiSuccessEnvelope<T>;
        return {
          data: env.data,
          serverTimeUtc: env.meta?.server_time_utc ?? new Date().toISOString(),
        };
      }

      return {
        data: parsed as T,
        serverTimeUtc: new Date().toISOString(),
      };
    } finally {
      clearTimeout(timer);
    }
  }
}
