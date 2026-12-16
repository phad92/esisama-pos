const SENSITIVE_KEY_PATTERN = /(secret|token|password|pin|verifier|authorization|cookie|private_key|api_key)/i;

/**
 * Recursively redacts secret-bearing fields before rendering diagnostic payloads
 * in the Quarantine Inspector or Audit Log UI (§8, §11).
 */
export function redactSensitiveFields(value: unknown): unknown {
  if (value === null || value === undefined) return value;
  if (Array.isArray(value)) {
    return value.map((item) => redactSensitiveFields(item));
  }
  if (typeof value === 'object') {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      if (SENSITIVE_KEY_PATTERN.test(k)) {
        out[k] = '[REDACTED]';
      } else {
        out[k] = redactSensitiveFields(v);
      }
    }
    return out;
  }
  return value;
}
