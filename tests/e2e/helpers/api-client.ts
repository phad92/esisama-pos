import { E2E_ENV, generateUuidV7 } from './env.js';

export interface ApiEnvelope<T> {
  ok: boolean;
  data?: T;
  error?: {
    code: string;
    message: string;
    details?: Record<string, unknown>;
    request_id?: string;
  };
  meta?: {
    request_id?: string;
    server_time_utc?: string;
  };
}

export interface LoginResponseData {
  access_token: string;
  refresh_token: string;
  user: {
    id: string;
    email: string;
    full_name: string;
  };
  tenant: {
    id: string;
    slug: string;
    name: string;
  };
  permissions: string[];
}

export class EsisamaApiClient {
  public accessToken: string | null = null;
  public refreshToken: string | null = null;
  public terminalId: string | null = null;
  public terminalSecret: string | null = null;

  constructor(private readonly baseUrl: string = E2E_ENV.apiBaseUrl) {}

  async request<T = unknown>(
    method: string,
    path: string,
    options: {
      body?: unknown;
      headers?: Record<string, string>;
      useTerminalAuth?: boolean;
      idempotencyKey?: string;
    } = {},
  ): Promise<{ status: number; json: ApiEnvelope<T>; rawText: string }> {
    const headers: Record<string, string> = {
      Accept: 'application/json',
      'X-Esisama-Client-Version': E2E_ENV.clientVersion,
      'X-Esisama-Schema-Version': E2E_ENV.schemaVersion,
      'X-Request-ID': generateUuidV7(),
      ...options.headers,
    };

    if (options.body !== undefined) {
      headers['Content-Type'] = 'application/json';
    }
    if (options.idempotencyKey) {
      headers['Idempotency-Key'] = options.idempotencyKey;
    }
    if (options.useTerminalAuth) {
      if (!this.terminalId || !this.terminalSecret) {
        throw new Error('Terminal credentials not configured on EsisamaApiClient.');
      }
      headers['X-Esisama-Terminal-Id'] = this.terminalId;
      headers['X-Esisama-Terminal-Secret'] = this.terminalSecret;
    } else if (this.accessToken) {
      headers['Authorization'] = `Bearer ${this.accessToken}`;
    }

    const res = await fetch(`${this.baseUrl}${path}`, {
      method,
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    });

    const rawText = await res.text();
    let json: ApiEnvelope<T>;
    try {
      json = JSON.parse(rawText) as ApiEnvelope<T>;
    } catch {
      json = {
        ok: res.ok,
        error: { code: 'NON_JSON_RESPONSE', message: rawText.slice(0, 300) },
      };
    }
    return { status: res.status, json, rawText };
  }

  async login(email: string, password: string, tenantId?: string): Promise<LoginResponseData> {
    const { status, json, rawText } = await this.request<LoginResponseData>('POST', '/api/v1/auth/login', {
      body: tenantId ? { email, password, tenant_id: tenantId } : { email, password },
    });
    if (status !== 200 || !json.ok || !json.data) {
      throw new Error(`Login failed (${status}): ${rawText}`);
    }
    this.accessToken = json.data.access_token;
    this.refreshToken = json.data.refresh_token;
    return json.data;
  }

  setTerminalCredentials(terminalId: string, terminalSecret: string): void {
    this.terminalId = terminalId;
    this.terminalSecret = terminalSecret;
  }
}
