import crypto from 'node:crypto';

export interface SignedEntitlementSnapshot {
  schema_version: number;
  key_id: string;
  payload: {
    grace_expires_at_utc: string;
    issued_at_utc: string;
    limits: {
      max_branches: number;
      max_terminals: number;
      max_users: number;
    };
    features: Record<string, boolean>;
    monotonic_seq: number;
    plan_code: string;
    revoked_user_ids: string[];
    subscription_status: string;
    tenant_id: string;
    terminal_id: string;
  };
  signature_b64: string;
}

/**
 * Recursively sorts object keys deterministically to match Python's
 * `json.dumps(payload, separators=(",", ":"), sort_keys=True)`.
 */
export function canonicalJson(value: unknown): string {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJson(item)).join(',')}]`;
  }
  const obj = value as Record<string, unknown>;
  const keys = Object.keys(obj).sort();
  const entries = keys.map((k) => `${JSON.stringify(k)}:${canonicalJson(obj[k])}`);
  return `{${entries.join(',')}}`;
}

export function verifyEntitlementSnapshotSignature(
  snapshot: SignedEntitlementSnapshot,
  publicKeyPem: string,
): boolean {
  const canonicalPayloadBytes = Buffer.from(canonicalJson(snapshot.payload), 'utf8');
  const signatureBytes = Buffer.from(snapshot.signature_b64, 'base64');
  return crypto.verify(null, canonicalPayloadBytes, publicKeyPem, signatureBytes);
}
