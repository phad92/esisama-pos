import type { ApiErrorEnvelope } from '@esisama/contracts';

export interface StructuredFieldError {
  field: string;
  message: string;
}

export class ApiClientError extends Error {
  public readonly status: number;
  public readonly code: string;
  public readonly requestId: string;
  public readonly fieldErrors: StructuredFieldError[];

  constructor(params: {
    message: string;
    status: number;
    code: string;
    requestId: string;
    fieldErrors?: StructuredFieldError[];
  }) {
    super(params.message);
    this.name = 'ApiClientError';
    this.status = params.status;
    this.code = params.code;
    this.requestId = params.requestId;
    this.fieldErrors = params.fieldErrors ?? [];
  }
}

function isRecord(val: unknown): val is Record<string, unknown> {
  return typeof val === 'object' && val !== null && !Array.isArray(val);
}

function sanitizeMessage(raw: string, status: number): string {
  // Never surface raw SQL, Python tracebacks, or internal host details to UI (§10)
  if (/traceback|sqlalchemy|psycopg|select\s+.*\s+from|stack\s*trace/i.test(raw)) {
    return status >= 500
      ? 'An unexpected server error occurred. Please retry or contact support with the Request ID.'
      : 'The request could not be processed.';
  }
  return raw;
}

function parseValidationDetails(details: unknown): StructuredFieldError[] {
  if (!Array.isArray(details)) return [];
  const errors: StructuredFieldError[] = [];
  for (const item of details) {
    if (!isRecord(item)) continue;
    const loc = Array.isArray(item.loc)
      ? item.loc.filter((part): part is string | number => typeof part === 'string' || typeof part === 'number').join('.')
      : typeof item.field === 'string'
        ? item.field
        : 'input';
    const msg = typeof item.msg === 'string'
      ? item.msg
      : typeof item.message === 'string'
        ? item.message
        : 'Invalid value';
    errors.push({ field: loc, message: sanitizeMessage(msg, 422) });
  }
  return errors;
}

export function parseApiErrorResponse(
  payload: unknown,
  status: number,
  fallbackRequestId: string,
): ApiClientError {
  if (isRecord(payload) && payload.ok === false && isRecord(payload.error)) {
    const env = payload as unknown as ApiErrorEnvelope;
    const code = typeof env.error.code === 'string' ? env.error.code : `HTTP_${status}`;
    const rawMsg = typeof env.error.message === 'string' ? env.error.message : 'Request failed';
    const reqId = typeof env.error.request_id === 'string' ? env.error.request_id : fallbackRequestId;
    const detailsRecord = isRecord(env.error.details) ? env.error.details : undefined;
    const fieldErrors = detailsRecord && Array.isArray(detailsRecord.fields)
      ? parseValidationDetails(detailsRecord.fields)
      : [];
    return new ApiClientError({
      code,
      status,
      requestId: reqId,
      message: sanitizeMessage(rawMsg, status),
      fieldErrors,
    });
  }

  // Fallback for standard FastAPI { detail: ... } validation payloads
  if (isRecord(payload) && 'detail' in payload) {
    if (typeof payload.detail === 'string') {
      return new ApiClientError({
        code: `HTTP_${status}`,
        status,
        requestId: fallbackRequestId,
        message: sanitizeMessage(payload.detail, status),
      });
    }
    const fieldErrors = parseValidationDetails(payload.detail);
    return new ApiClientError({
      code: 'VALIDATION_ERROR',
      status,
      requestId: fallbackRequestId,
      message: fieldErrors[0]?.message ?? 'Validation failed. Please check your input.',
      fieldErrors,
    });
  }

  return new ApiClientError({
    code: status >= 500 ? 'INTERNAL_ERROR' : `HTTP_${status}`,
    status,
    requestId: fallbackRequestId,
    message:
      status >= 500
        ? 'Service temporarily unavailable. Please retry using the Request ID.'
        : `Request failed with status ${status}.`,
  });
}
